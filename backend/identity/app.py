"""Appam Identity Service.

SQLite is the local/dev persistence adapter. Replace it with PostgreSQL before
multi-replica production deployment; JWT and refresh-token contracts remain stable.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generator

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, Field, field_validator

SERVICE_VERSION = "0.2.0"
DATABASE_PATH = os.getenv("IDENTITY_DATABASE_PATH", "/data/identity.sqlite3")
APP_ENV = os.getenv("APP_ENV", "development").lower()
JWT_ALGORITHM = "HS256"
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
OTP_TTL_SECONDS = int(os.getenv("IDENTITY_OTP_TTL_SECONDS", "600"))
OTP_PEPPER = os.getenv("IDENTITY_OTP_PEPPER") or JWT_SECRET or "local-development-only-change-this-secret-before-deploying"
ACCESS_TTL_SECONDS = int(os.getenv("IDENTITY_ACCESS_TTL_SECONDS", "900"))
REFRESH_TTL_SECONDS = int(os.getenv("IDENTITY_REFRESH_TTL_SECONDS", "2592000"))
MAX_LOGIN_FAILURES = int(os.getenv("IDENTITY_MAX_LOGIN_FAILURES", "8"))
LOGIN_WINDOW_SECONDS = int(os.getenv("IDENTITY_LOGIN_WINDOW_SECONDS", "900"))
password_hash = PasswordHash.recommended()

if APP_ENV == "production" and len(JWT_SECRET) < 32:
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

app = FastAPI(title="Appam Identity Service", version=SERVICE_VERSION)


def now_ts() -> int:
    return int(time.time())


def normalize_contact(value: str) -> tuple[str, str]:
    value = value.strip()
    if "@" in value:
        value = value.lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid email address.")
        return "email", value
    digits = value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    digits = re.sub(r"[\s()\-]", "", digits)
    if digits.startswith("+"):
        digits = digits[1:]
    if digits.startswith("0098"):
        digits = digits[2:]
    if digits.startswith("98") and len(digits) == 12:
        digits = "0" + digits[2:]
    if not re.fullmatch(r"09\d{9}", digits):
        raise ValueError("Enter a valid email or Iranian mobile number.")
    return "phone", digits


def connect() -> sqlite3.Connection:
    path = Path(DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    return conn


@contextmanager
def db() -> Generator[sqlite3.Connection, None, None]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY, contact_type TEXT NOT NULL, contact TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL, is_verified INTEGER NOT NULL DEFAULT 0,
          is_active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS roles (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE
        );
        CREATE TABLE IF NOT EXISTS user_roles (
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          role_id INTEGER NOT NULL REFERENCES roles(id), PRIMARY KEY(user_id, role_id)
        );
        CREATE TABLE IF NOT EXISTS verification_challenges (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          code_hash TEXT NOT NULL, expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          consumed_at INTEGER, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS refresh_tokens (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          token_hash TEXT NOT NULL UNIQUE, expires_at INTEGER NOT NULL,
          revoked_at INTEGER, replaced_by TEXT, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS login_attempts (
          contact TEXT NOT NULL, attempted_at INTEGER NOT NULL, succeeded INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS password_reset_challenges (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          code_hash TEXT NOT NULL, expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          consumed_at INTEGER, created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_password_reset_user_time ON password_reset_challenges(user_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_login_attempts_contact_time ON login_attempts(contact, attempted_at);
        CREATE INDEX IF NOT EXISTS idx_refresh_user ON refresh_tokens(user_id);
        """)
        conn.execute("INSERT OR IGNORE INTO roles(name) VALUES ('user'), ('admin')")


@app.on_event("startup")
def startup() -> None:
    init_db()


class SignupRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    phone_or_email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=10, max_length=128)
    @field_validator("phone_or_email")
    @classmethod
    def validate_contact(cls, value: str) -> str:
        return normalize_contact(value)[1]
    @field_validator("password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        if not any(c.isalpha() for c in value) or not any(c.isdigit() for c in value):
            raise ValueError("Password must contain letters and numbers.")
        return value


class LoginRequest(BaseModel):
    phone_or_email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class VerifyRequest(BaseModel):
    challenge_id: str
    code: str = Field(pattern=r"^\d{6}$")


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=30, max_length=512)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=30, max_length=512)


class RoleRequest(BaseModel):
    role: str = Field(pattern=r"^(user|admin)$")


def issue_access_token(user: sqlite3.Row, roles: list[str]) -> str:
    now = now_ts()
    claims = {
        "sub": user["id"], "roles": roles, "iss": "appam-identity",
        "iat": now, "exp": now + ACCESS_TTL_SECONDS,
        "jti": secrets.token_urlsafe(12), "type": "access",
    }
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)


def issue_refresh_token(conn: sqlite3.Connection, user_id: str) -> str:
    raw = secrets.token_urlsafe(48)
    conn.execute(
        "INSERT INTO refresh_tokens(id,user_id,token_hash,expires_at,created_at) VALUES(?,?,?,?,?)",
        (str(uuid.uuid4()), user_id, hashlib.sha256(raw.encode()).hexdigest(),
         now_ts() + REFRESH_TTL_SECONDS, now_ts()),
    )
    return raw


def roles_for(conn: sqlite3.Connection, user_id: str) -> list[str]:
    return [r["name"] for r in conn.execute(
        "SELECT roles.name FROM roles JOIN user_roles ON roles.id=user_roles.role_id WHERE user_roles.user_id=? ORDER BY roles.name",
        (user_id,),
    ).fetchall()]


def auth_response(conn: sqlite3.Connection, user: sqlite3.Row) -> dict:
    roles = roles_for(conn, user["id"])
    return {
        "token_type": "Bearer",
        "access_token": issue_access_token(user, roles),
        "expires_in": ACCESS_TTL_SECONDS,
        "refresh_token": issue_refresh_token(conn, user["id"]),
        "user": {"id": user["id"], "contact": user["contact"],
                 "contact_type": user["contact_type"], "is_verified": bool(user["is_verified"]),
                 "roles": roles},
    }


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization[7:].strip()
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM], issuer="appam-identity")
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Wrong token type or subject")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Access token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid access token.")
    with db() as conn:
        user = conn.execute("SELECT id,contact,is_active FROM users WHERE id=?", (claims["sub"],)).fetchone()
        if not user or not user["is_active"]:
            raise HTTPException(status_code=401, detail="Account is unavailable.")
        return {"id": user["id"], "contact": user["contact"], "roles": roles_for(conn, user["id"])}


def require_admin(user: dict = Depends(current_user)) -> dict:
    if "admin" not in user["roles"]:
        raise HTTPException(status_code=403, detail="Administrator role required.")
    return user


def record_login_attempt(conn: sqlite3.Connection, contact: str, succeeded: bool) -> None:
    cutoff = now_ts() - LOGIN_WINDOW_SECONDS
    conn.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (cutoff,))
    conn.execute("INSERT INTO login_attempts(contact,attempted_at,succeeded) VALUES(?,?,?)",
                 (contact, now_ts(), int(succeeded)))


@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"service": "identity", "status": "ok", "version": SERVICE_VERSION}


@app.post("/v1/auth/signup", status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest):
    kind, contact = normalize_contact(payload.phone_or_email)
    with db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE contact=?", (contact,)).fetchone():
            raise HTTPException(status_code=409, detail="An account with this contact already exists.")
        user_id = str(uuid.uuid4())
        timestamp = now_ts()
        conn.execute(
            "INSERT INTO users(id,contact_type,contact,password_hash,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (user_id, kind, contact, password_hash.hash(payload.password), timestamp, timestamp),
        )
        role_id = conn.execute("SELECT id FROM roles WHERE name='user'").fetchone()["id"]
        conn.execute("INSERT INTO user_roles(user_id,role_id) VALUES(?,?)", (user_id, role_id))
        code = f"{secrets.randbelow(1_000_000):06d}"
        challenge_id = str(uuid.uuid4())
        code_digest = hmac.new(OTP_PEPPER.encode(), f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()
        conn.execute(
            "INSERT INTO verification_challenges(id,user_id,code_hash,expires_at,created_at) VALUES(?,?,?,?,?)",
            (challenge_id, user_id, code_digest, timestamp + OTP_TTL_SECONDS, timestamp),
        )
        result = {"id": user_id, "contact": contact, "contact_type": kind,
                  "verification_required": True, "challenge_id": challenge_id,
                  "expires_in": OTP_TTL_SECONDS}
        # Only expose OTP in local development so automated/manual local tests can verify.
        if APP_ENV in ("development", "test"):
            result["development_verification_code"] = code
    from otp_delivery import deliver_otp
    try:
        deliver_otp(kind=kind, destination=contact, code=code, purpose="signup")
    except Exception as exc:
        raise HTTPException(status_code=503, detail={"message":"Verification delivery is temporarily unavailable. Retry using the challenge ID.","challenge_id":challenge_id}) from exc
    return result


@app.post("/v1/auth/verify")
def verify_contact(payload: VerifyRequest):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        challenge = conn.execute(
            "SELECT * FROM verification_challenges WHERE id=?", (payload.challenge_id,)
        ).fetchone()
        if not challenge or challenge["consumed_at"] or challenge["expires_at"] < now_ts():
            raise HTTPException(status_code=400, detail="Verification challenge is invalid or expired.")
        if challenge["attempts"] >= 5:
            raise HTTPException(status_code=429, detail="Too many verification attempts.")
        expected = hmac.new(OTP_PEPPER.encode(), f"{payload.challenge_id}:{payload.code}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, challenge["code_hash"]):
            conn.execute("UPDATE verification_challenges SET attempts=attempts+1 WHERE id=?",
                         (payload.challenge_id,))
            verification_failed = True
        else:
            verification_failed = False
            conn.execute("UPDATE verification_challenges SET consumed_at=? WHERE id=?",
                         (now_ts(), payload.challenge_id))
            conn.execute("UPDATE users SET is_verified=1,updated_at=? WHERE id=?",
                         (now_ts(), challenge["user_id"]))
            user = conn.execute("SELECT * FROM users WHERE id=?", (challenge["user_id"],)).fetchone()
            response = {"verified": True, **auth_response(conn, user)}
    if verification_failed:
        raise HTTPException(status_code=400, detail="Incorrect verification code.")
    return response


@app.post("/v1/auth/login")
def login(payload: LoginRequest, request: Request):
    try:
        _, contact = normalize_contact(payload.phone_or_email)
    except ValueError:
        contact = payload.phone_or_email.strip().lower()
    with db() as conn:
        cutoff = now_ts() - LOGIN_WINDOW_SECONDS
        failures = conn.execute(
            "SELECT COUNT(*) AS n FROM login_attempts WHERE contact=? AND attempted_at>=? AND succeeded=0",
            (contact, cutoff),
        ).fetchone()["n"]
        if failures >= MAX_LOGIN_FAILURES:
            too_many_attempts = True
            login_error = None
            response = None
        else:
            too_many_attempts = False
            user = conn.execute("SELECT * FROM users WHERE contact=?", (contact,)).fetchone()
            valid = bool(user and password_hash.verify(payload.password, user["password_hash"]))
            record_login_attempt(conn, contact, valid)
            if not valid or not user or not user["is_active"]:
                login_error = "invalid"
                response = None
            elif not user["is_verified"]:
                login_error = "unverified"
                response = None
            else:
                login_error = None
                response = auth_response(conn, user)
    if too_many_attempts:
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")
    if login_error == "invalid":
        raise HTTPException(status_code=401, detail="Invalid contact or password.")
    if login_error == "unverified":
        raise HTTPException(status_code=403, detail="Verify your contact before signing in.")
    return response


@app.post("/v1/auth/refresh")
def refresh(payload: RefreshRequest):
    digest = hashlib.sha256(payload.refresh_token.encode()).hexdigest()
    with db() as conn:
        # Serialize refresh-token consumption to prevent concurrent double rotation.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM refresh_tokens WHERE token_hash=?", (digest,)).fetchone()
        if not row or row["revoked_at"] or row["expires_at"] < now_ts():
            raise HTTPException(status_code=401, detail="Refresh token is invalid or expired.")
        user = conn.execute("SELECT * FROM users WHERE id=? AND is_active=1", (row["user_id"],)).fetchone()
        if not user:
            raise HTTPException(status_code=401, detail="Account is unavailable.")
        replacement = issue_refresh_token(conn, user["id"])
        replacement_hash = hashlib.sha256(replacement.encode()).hexdigest()
        replacement_row = conn.execute("SELECT id FROM refresh_tokens WHERE token_hash=?",
                                       (replacement_hash,)).fetchone()
        conn.execute("UPDATE refresh_tokens SET revoked_at=?,replaced_by=? WHERE id=?",
                     (now_ts(), replacement_row["id"], row["id"]))
        return {"token_type":"Bearer","access_token":issue_access_token(user,roles_for(conn,user["id"])),
                "expires_in":ACCESS_TTL_SECONDS,"refresh_token":replacement}


@app.post("/v1/auth/logout", status_code=204)
def logout(payload: LogoutRequest):
    digest = hashlib.sha256(payload.refresh_token.encode()).hexdigest()
    with db() as conn:
        conn.execute("UPDATE refresh_tokens SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                     (now_ts(), digest))
    return None


@app.get("/v1/auth/me")
def me(user: dict = Depends(current_user)):
    return {"user": user}


@app.get("/v1/users")
def list_users(_admin: dict = Depends(require_admin), limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(status_code=400, detail="Invalid pagination.")
    with db() as conn:
        rows = conn.execute(
            """SELECT u.id,u.contact,u.contact_type,u.is_verified,u.is_active,u.created_at,
                      COALESCE(GROUP_CONCAT(r.name), '') AS roles_csv
               FROM users u
               LEFT JOIN user_roles ur ON ur.user_id=u.id
               LEFT JOIN roles r ON r.id=ur.role_id
               GROUP BY u.id
               ORDER BY u.created_at DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        items = []
        for row in rows:
            item = dict(row)
            item["roles"] = [role for role in item.pop("roles_csv").split(",") if role]
            items.append(item)
        return {"items":items, "total":total, "limit":limit, "offset":offset}


@app.put("/v1/users/{user_id}/role")
def assign_role(user_id: str, payload: RoleRequest, _admin: dict = Depends(require_admin)):
    with db() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(status_code=404, detail="User not found.")
        role = conn.execute("SELECT id FROM roles WHERE name=?", (payload.role,)).fetchone()
        conn.execute("INSERT OR IGNORE INTO user_roles(user_id,role_id) VALUES(?,?)",
                     (user_id, role["id"]))
        return {"user_id":user_id,"role":payload.role,"assigned":True}


@app.delete("/v1/users/{user_id}/role/{role_name}")
def remove_role(user_id: str, role_name: str, admin: dict = Depends(require_admin)):
    if role_name not in ("user", "admin"):
        raise HTTPException(status_code=422, detail="Unknown role.")
    if role_name == "admin" and user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot remove your own administrator role.")
    with db() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(status_code=404, detail="User not found.")
        if role_name == "admin":
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE r.name='admin'"
            ).fetchone()["n"]
            is_admin = conn.execute(
                "SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=? AND r.name='admin'",
                (user_id,),
            ).fetchone()
            if is_admin and count <= 1:
                raise HTTPException(status_code=409, detail="The last administrator role cannot be removed.")
        conn.execute(
            "DELETE FROM user_roles WHERE user_id=? AND role_id=(SELECT id FROM roles WHERE name=?)",
            (user_id, role_name),
        )
    return {"user_id":user_id,"role":role_name,"removed":True}


class UserStatusRequest(BaseModel):
    is_active: bool


@app.patch("/v1/users/{user_id}/status")
def set_user_status(user_id: str, payload: UserStatusRequest,
                    admin: dict = Depends(require_admin)):
    if user_id == admin["id"] and not payload.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own account.")
    with db() as conn:
        result = conn.execute(
            "UPDATE users SET is_active=?,updated_at=? WHERE id=?",
            (int(payload.is_active), now_ts(), user_id),
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="User not found.")
        return {"user_id": user_id, "is_active": payload.is_active}


from security_routes import router as security_router
app.include_router(security_router)
