"""Password recovery routes with non-enumerating requests and one-time challenges."""
from __future__ import annotations
import hashlib, hmac, os, secrets, sqlite3, time, uuid
from database import connect_database
from fastapi import APIRouter, HTTPException
from pwdlib import PasswordHash
from pydantic import BaseModel, Field, field_validator
from otp_delivery import deliver_otp

router = APIRouter()
DB_PATH = os.getenv("IDENTITY_DATABASE_PATH", "/data/identity.sqlite3")
PEPPER = os.getenv("IDENTITY_OTP_PEPPER") or os.getenv("IDENTITY_JWT_SECRET", "local-development-only-change-this-secret-before-deploying")
hasher = PasswordHash.recommended()
TTL = int(os.getenv("IDENTITY_PASSWORD_RESET_TTL_SECONDS", "600"))
COOLDOWN = int(os.getenv("IDENTITY_OTP_RESEND_COOLDOWN_SECONDS", "60"))

def connect():
    return connect_database(
        database_url=os.getenv("IDENTITY_DATABASE_URL"),
        database_path=DB_PATH,
    )

def code_hash(cid, code):
    return hmac.new(PEPPER.encode(),f"{cid}:{code}".encode(),hashlib.sha256).hexdigest()

def ascii_digits(value: str) -> str:
    return value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def normalize(value):
    value=value.strip()
    if "@" in value:
        contact=value.lower()
        import re
        if not re.fullmatch(r"[^\\s@]+@[^\\s@]+\\.[^\\s@]+", contact):
            raise ValueError("Invalid email address")
        return "email",contact
    digits=ascii_digits(value)
    digits="".join(ch for ch in digits if ch.isdigit())
    if digits.startswith("0098") and len(digits)==14: digits="0"+digits[4:]
    if digits.startswith("98") and len(digits)==12: digits="0"+digits[2:]
    if len(digits)!=11 or not digits.startswith("09"): raise ValueError("Invalid contact")
    return "phone",digits

class ResendVerification(BaseModel):
    challenge_id: str

class ResetRequest(BaseModel):
    phone_or_email: str = Field(min_length=5,max_length=254)

class ResetConfirm(BaseModel):
    challenge_id: str
    code: str = Field(pattern=r"^\d{6}$")
    new_password: str = Field(min_length=10,max_length=128)

    @field_validator("code", mode="before")
    @classmethod
    def normalize_code(cls, value):
        return ascii_digits(str(value))

    @field_validator("new_password")
    @classmethod
    def strong_password(cls, value: str) -> str:
        if not any(character.isalpha() for character in value) or not any(character.isdigit() for character in value):
            raise ValueError("Password must contain letters and numbers.")
        return value

@router.post("/v1/auth/verification/resend",status_code=202)
def resend_verification(payload: ResendVerification):
    conn=connect()
    try:
        old=conn.execute(
            "SELECT v.user_id,u.contact_type,u.contact,u.is_verified FROM verification_challenges v "
            "JOIN users u ON u.id=v.user_id WHERE v.id=?" +
            (" FOR UPDATE OF v, u" if conn.is_postgres else ""),
            (payload.challenge_id,),
        ).fetchone()
        if not old or old["is_verified"]:
            raise HTTPException(404,"Verification challenge not found.")
        now=int(time.time())
        recent=conn.execute(
            "SELECT created_at FROM verification_challenges WHERE user_id=? ORDER BY created_at DESC LIMIT 1",
            (old["user_id"],),
        ).fetchone()
        if recent and now-recent["created_at"]<COOLDOWN:
            raise HTTPException(429,"Please wait before requesting another code.")
        code=f"{secrets.randbelow(1000000):06d}"
        cid=str(uuid.uuid4())
        conn.execute(
            "INSERT INTO verification_challenges(id,user_id,code_hash,expires_at,created_at) VALUES(?,?,?,?,?)",
            (cid,old["user_id"],code_hash(cid,code),now+TTL,now),
        )
        conn.commit()
    finally:
        conn.close()

    try:
        deliver_otp(kind=old["contact_type"],destination=old["contact"],code=code,purpose="signup")
    except Exception as exc:
        # Keep the previous challenge usable when delivery of the replacement fails.
        cleanup=connect()
        try:
            cleanup.execute(
                "DELETE FROM verification_challenges WHERE id=? AND consumed_at IS NULL",
                (cid,),
            )
            cleanup.commit()
        finally:
            cleanup.close()
        raise HTTPException(
            503,
            detail={
                "message":"Verification delivery is temporarily unavailable.",
                "challenge_id":payload.challenge_id,
            },
        ) from exc

    # A replacement becomes authoritative only after the provider accepted delivery.
    finalize=connect()
    try:
        finalize.execute(
            "UPDATE verification_challenges SET consumed_at=? "
            "WHERE user_id=? AND id<>? AND consumed_at IS NULL",
            (int(time.time()),old["user_id"],cid),
        )
        finalize.commit()
    finally:
        finalize.close()

    result={"accepted":True,"challenge_id":cid,"expires_in":TTL}
    if os.getenv("APP_ENV","development").lower()!="production":
        result["development_verification_code"]=code
    return result

@router.post("/v1/auth/password-reset/request",status_code=202)
def request_reset(payload: ResetRequest):
    """Enumeration-safe password reset: all outcomes share the same public response shape."""
    generic = {"accepted": True, "challenge_id": str(uuid.uuid4()), "expires_in": TTL}
    try:
        kind, contact = normalize(payload.phone_or_email)
    except ValueError:
        return generic

    conn = connect()
    try:
        user = conn.execute(
            "SELECT id FROM users WHERE contact=? AND is_active=1 AND is_verified=1"
            + (" FOR UPDATE" if conn.is_postgres else ""),
            (contact,),
        ).fetchone()
        if not user:
            return generic

        now = int(time.time())
        last = conn.execute(
            "SELECT created_at FROM password_reset_challenges WHERE user_id=? ORDER BY created_at DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
        if last and now - last["created_at"] < COOLDOWN:
            return generic

        code = f"{secrets.randbelow(1000000):06d}"
        challenge_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO password_reset_challenges(id,user_id,code_hash,expires_at,created_at) VALUES(?,?,?,?,?)",
            (challenge_id, user["id"], code_hash(challenge_id, code), now + TTL, now),
        )
        conn.commit()
    finally:
        conn.close()

    try:
        deliver_otp(kind=kind, destination=contact, code=code, purpose="password reset")
    except Exception:
        # Do not turn provider outages into an account-existence oracle.
        return generic

    result = {"accepted": True, "challenge_id": challenge_id, "expires_in": TTL}
    if os.getenv("APP_ENV", "development").lower() != "production":
        result["development_verification_code"] = code
    return result


@router.post("/v1/auth/password-reset/confirm")
def confirm_reset(payload: ResetConfirm):
    if not any(c.isalpha() for c in payload.new_password) or not any(c.isdigit() for c in payload.new_password):
        raise HTTPException(422,"Password must contain letters and numbers.")
    conn=connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row=conn.execute("SELECT * FROM password_reset_challenges WHERE id=?" + (" FOR UPDATE" if conn.is_postgres else ""),(payload.challenge_id,)).fetchone()
        now=int(time.time())
        if not row or row["consumed_at"] or row["expires_at"]<now or row["attempts"]>=5:
            raise HTTPException(400,"Reset challenge is invalid or expired.")
        if not hmac.compare_digest(code_hash(payload.challenge_id,payload.code),row["code_hash"]):
            conn.execute("UPDATE password_reset_challenges SET attempts=attempts+1 WHERE id=?",(payload.challenge_id,))
            conn.commit()
            raise HTTPException(400,"Incorrect verification code.")
        conn.execute("UPDATE password_reset_challenges SET consumed_at=? WHERE id=?",(now,payload.challenge_id))
        conn.execute("UPDATE users SET password_hash=?,updated_at=? WHERE id=?",
                     (hasher.hash(payload.new_password),now,row["user_id"]))
        conn.execute("UPDATE refresh_tokens SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",(now,row["user_id"]))
        conn.execute("UPDATE password_reset_challenges SET consumed_at=? WHERE user_id=? AND consumed_at IS NULL",(now,row["user_id"]))
        conn.commit()
        return {"password_reset":True,"sessions_revoked":True}
    finally: conn.close()
