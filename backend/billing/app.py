"""Appam Billing Service: IRR checkout, subscription entitlements and wallet ledger."""
from __future__ import annotations

import json
import hmac
import os
import re
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Generator, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from providers import PaymentProviderError, ZarinpalProvider

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("BILLING_DATABASE_PATH", "/data/billing.sqlite3")
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
CALLBACK_URL = os.getenv(
    "BILLING_CALLBACK_URL",
    "http://localhost:8080/api/billing/v1/payments/zarinpal/callback",
)
BILLING_RETURN_URL = os.getenv("BILLING_RETURN_URL", "").strip()
ZARINPAL_MERCHANT_ID = os.getenv("BILLING_ZARINPAL_MERCHANT_ID", "").strip()
ZARINPAL_SANDBOX = os.getenv("BILLING_ZARINPAL_SANDBOX", "true").lower() in ("1", "true", "yes")
MIN_WALLET_TOPUP_RIAL = int(os.getenv("BILLING_MIN_TOPUP_RIAL", "100000"))
MAX_WALLET_TOPUP_RIAL = int(os.getenv("BILLING_MAX_TOPUP_RIAL", "500000000"))
ORDER_TTL_SECONDS = int(os.getenv("BILLING_ORDER_TTL_SECONDS", "1800"))
ADMIN_INTERNAL_TOKEN = os.getenv("ADMIN_INTERNAL_TOKEN", "")
if APP_ENV == "production" and (len(ADMIN_INTERNAL_TOKEN) < 32 or any(marker in ADMIN_INTERNAL_TOKEN.lower() for marker in ("local-", "replace-with", "change-this", "example-secret"))):
    raise RuntimeError("ADMIN_INTERNAL_TOKEN must contain at least 32 characters in production.")
if not ADMIN_INTERNAL_TOKEN:
    ADMIN_INTERNAL_TOKEN = "local-admin-internal-token-change-before-production"

# Previously published prices were 899,000 and 2,499,000 Tomans.
# The accounting and PSP contract is Rial (1 Toman = 10 Rial).
PLAN_CATALOG = (
    {"id": "pro-monthly", "name": "Pro ماهانه", "amount_rial": 8_990_000,
     "duration_days": 30, "description": "اشتراک Pro سی روزه"},
    {"id": "pro-quarterly", "name": "Pro سه‌ماهه", "amount_rial": 24_990_000,
     "duration_days": 90, "description": "اشتراک Pro نود روزه"},
)

if APP_ENV == "production" and (len(JWT_SECRET) < 32 or any(marker in JWT_SECRET.lower() for marker in ("replace-with", "change-this", "local-development", "example-secret"))):
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"
if APP_ENV == "production" and not CALLBACK_URL.startswith("https://"):
    raise RuntimeError("BILLING_CALLBACK_URL must use HTTPS in production.")
if APP_ENV == "production" and BILLING_RETURN_URL and not BILLING_RETURN_URL.startswith("https://"):
    raise RuntimeError("BILLING_RETURN_URL must use HTTPS in production.")

app = FastAPI(title="Appam Billing Service", version=SERVICE_VERSION)


def now_ts() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    path = Path(DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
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
        CREATE TABLE IF NOT EXISTS billing_plans (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, amount_rial INTEGER NOT NULL CHECK(amount_rial>0),
          duration_days INTEGER NOT NULL CHECK(duration_days>0), currency TEXT NOT NULL DEFAULT 'IRR',
          is_active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS billing_orders (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          order_type TEXT NOT NULL CHECK(order_type IN ('subscription','wallet_topup')),
          plan_id TEXT REFERENCES billing_plans(id),
          amount_rial INTEGER NOT NULL CHECK(amount_rial>0),
          currency TEXT NOT NULL DEFAULT 'IRR',
          status TEXT NOT NULL CHECK(status IN ('creating','pending','paid','failed','cancelled')),
          provider TEXT NOT NULL,
          idempotency_key TEXT NOT NULL,
          authority TEXT UNIQUE,
          payment_url TEXT,
          provider_ref_id TEXT,
          failure_code TEXT,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL,
          paid_at INTEGER,
          UNIQUE(user_id,idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS idx_billing_orders_owner_created
          ON billing_orders(user_id,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_billing_orders_status_expiry
          ON billing_orders(status,expires_at);
        CREATE TABLE IF NOT EXISTS subscriptions (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          plan_id TEXT NOT NULL REFERENCES billing_plans(id),
          order_id TEXT NOT NULL UNIQUE REFERENCES billing_orders(id),
          starts_at INTEGER NOT NULL,
          ends_at INTEGER NOT NULL,
          status TEXT NOT NULL CHECK(status IN ('active','cancelled')),
          created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_subscriptions_owner_end
          ON subscriptions(user_id,status,ends_at DESC);
        CREATE TABLE IF NOT EXISTS wallet_accounts (
          user_id TEXT PRIMARY KEY,
          balance_rial INTEGER NOT NULL DEFAULT 0 CHECK(balance_rial>=0),
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS wallet_transactions (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          entry_type TEXT NOT NULL CHECK(entry_type IN ('credit','debit')),
          amount_rial INTEGER NOT NULL CHECK(amount_rial>0),
          balance_after_rial INTEGER NOT NULL CHECK(balance_after_rial>=0),
          reference_type TEXT NOT NULL,
          reference_id TEXT NOT NULL,
          idempotency_key TEXT NOT NULL,
          description TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          UNIQUE(user_id,reference_type,reference_id),
          UNIQUE(user_id,idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS idx_wallet_transactions_owner_created
          ON wallet_transactions(user_id,created_at DESC);
        """)
        timestamp = now_ts()
        for plan in PLAN_CATALOG:
            conn.execute(
                """INSERT OR IGNORE INTO billing_plans
                   (id,name,amount_rial,duration_days,currency,is_active,created_at,updated_at)
                   VALUES(?,?,?,?, 'IRR',1,?,?)""",
                (plan["id"], plan["name"], plan["amount_rial"], plan["duration_days"],
                 timestamp, timestamp),
            )


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app.router.lifespan_context = lifespan


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    try:
        claims = jwt.decode(
            authorization[7:].strip(), JWT_SECRET, algorithms=["HS256"],
            issuer="appam-identity",
        )
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Invalid access claims")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Access token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid access token.")
    return {"id": claims["sub"]}


def get_payment_provider() -> ZarinpalProvider:
    provider = ZarinpalProvider(
        merchant_id=ZARINPAL_MERCHANT_ID,
        callback_url=CALLBACK_URL,
        sandbox=ZARINPAL_SANDBOX,
    )
    if not provider.is_configured:
        raise HTTPException(
            status_code=503,
            detail="Payment provider is not configured. Set BILLING_ZARINPAL_MERCHANT_ID and BILLING_CALLBACK_URL.",
        )
    return provider


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    plan_id: str = Field(min_length=3, max_length=80)
    idempotency_key: str = Field(min_length=12, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def safe_idempotency_key(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._:-]{12,128}", value):
            raise ValueError("Idempotency key contains unsupported characters.")
        return value


class WalletTopupRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    amount_rial: int = Field(ge=MIN_WALLET_TOPUP_RIAL, le=MAX_WALLET_TOPUP_RIAL)
    idempotency_key: str = Field(min_length=12, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def safe_idempotency_key(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._:-]{12,128}", value):
            raise ValueError("Idempotency key contains unsupported characters.")
        return value



def callback_redirect(result: str, order_id: str, provider_ref_id: str | None = None):
    """Redirect only to a server-configured return URL; never accept a browser-supplied URL."""
    if not BILLING_RETURN_URL:
        return None
    parsed = urlsplit(BILLING_RETURN_URL)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update({"payment": result, "order_id": order_id})
    if provider_ref_id:
        query["ref_id"] = str(provider_ref_id)
    target = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
    return RedirectResponse(url=target, status_code=303)

def provider_dependency_error(provider: ZarinpalProvider) -> None:
    if not provider.is_configured:
        raise HTTPException(status_code=503, detail="Payment provider is not configured.")


def plan_view(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "name": row["name"], "amount_rial": row["amount_rial"],
        "amount_toman": row["amount_rial"] // 10, "currency": "IRR",
        "duration_days": row["duration_days"], "is_active": bool(row["is_active"]),
    }


def order_view(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "type": row["order_type"], "plan_id": row["plan_id"],
        "amount_rial": row["amount_rial"], "currency": row["currency"],
        "status": row["status"], "provider": row["provider"],
        "payment_url": row["payment_url"], "provider_ref_id": row["provider_ref_id"],
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "paid_at": row["paid_at"],
    }


def owned_order(conn: sqlite3.Connection, order_id: str, user_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM billing_orders WHERE id=? AND user_id=?", (order_id, user_id)
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Payment order not found.")
    return row


def reserve_order(
    *,
    user_id: str,
    order_type: Literal["subscription", "wallet_topup"],
    plan_id: str | None,
    amount_rial: int,
    idempotency_key: str,
) -> tuple[sqlite3.Row, bool]:
    timestamp = now_ts()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM billing_orders WHERE user_id=? AND idempotency_key=?",
            (user_id, idempotency_key),
        ).fetchone()
        if existing:
            if (existing["order_type"] != order_type or existing["plan_id"] != plan_id
                    or existing["amount_rial"] != amount_rial):
                raise HTTPException(status_code=409, detail="Idempotency key was already used for a different purchase.")
            return existing, False
        order_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO billing_orders
               (id,user_id,order_type,plan_id,amount_rial,currency,status,provider,
                idempotency_key,created_at,updated_at,expires_at)
               VALUES(?,?,?,?,?,'IRR','creating','zarinpal',?,?,?,?)""",
            (order_id, user_id, order_type, plan_id, amount_rial, idempotency_key,
             timestamp, timestamp, timestamp + ORDER_TTL_SECONDS),
        )
        row = conn.execute("SELECT * FROM billing_orders WHERE id=?", (order_id,)).fetchone()
        return row, True


async def create_gateway_order(
    *,
    user_id: str,
    order_type: Literal["subscription", "wallet_topup"],
    plan_id: str | None,
    amount_rial: int,
    idempotency_key: str,
    description: str,
    provider: ZarinpalProvider,
) -> dict:
    row, is_new = reserve_order(
        user_id=user_id, order_type=order_type, plan_id=plan_id,
        amount_rial=amount_rial, idempotency_key=idempotency_key,
    )
    if not is_new:
        if row["status"] == "creating":
            raise HTTPException(status_code=409, detail="Payment request is still being initialized; retry shortly.")
        return {"order": order_view(row), "replayed": True}
    try:
        gateway = await provider.create_payment(
            amount_rial=amount_rial,
            description=description,
            metadata={"order_id": row["id"]},
        )
    except PaymentProviderError as exc:
        with db() as conn:
            conn.execute(
                "UPDATE billing_orders SET status='failed',failure_code=?,updated_at=? WHERE id=? AND status='creating'",
                (str(exc.code or "provider_error")[:80], now_ts(), row["id"]),
            )
        raise HTTPException(status_code=502, detail="Payment gateway could not initialize the transaction.") from exc
    with db() as conn:
        updated = conn.execute(
            """UPDATE billing_orders SET status='pending',authority=?,payment_url=?,updated_at=?
               WHERE id=? AND status='creating'""",
            (gateway["authority"], gateway["payment_url"], now_ts(), row["id"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="Payment order state changed during gateway initialization.")
        saved = conn.execute("SELECT * FROM billing_orders WHERE id=?", (row["id"],)).fetchone()
        return {"order": order_view(saved), "replayed": False}


def ensure_wallet(conn: sqlite3.Connection, user_id: str) -> sqlite3.Row:
    timestamp = now_ts()
    conn.execute(
        "INSERT OR IGNORE INTO wallet_accounts(user_id,balance_rial,created_at,updated_at) VALUES(?,0,?,?)",
        (user_id, timestamp, timestamp),
    )
    return conn.execute("SELECT * FROM wallet_accounts WHERE user_id=?", (user_id,)).fetchone()


def write_wallet_transaction(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    entry_type: Literal["credit", "debit"],
    amount_rial: int,
    reference_type: str,
    reference_id: str,
    idempotency_key: str,
    description: str,
) -> sqlite3.Row:
    account = ensure_wallet(conn, user_id)
    current = account["balance_rial"]
    updated_balance = current + amount_rial if entry_type == "credit" else current - amount_rial
    if updated_balance < 0:
        raise HTTPException(status_code=402, detail="Insufficient wallet balance.")
    timestamp = now_ts()
    conn.execute(
        "UPDATE wallet_accounts SET balance_rial=?,updated_at=? WHERE user_id=?",
        (updated_balance, timestamp, user_id),
    )
    transaction_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO wallet_transactions
           (id,user_id,entry_type,amount_rial,balance_after_rial,reference_type,reference_id,
            idempotency_key,description,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (transaction_id, user_id, entry_type, amount_rial, updated_balance, reference_type,
         reference_id, idempotency_key, description[:240], timestamp),
    )
    return conn.execute("SELECT * FROM wallet_transactions WHERE id=?", (transaction_id,)).fetchone()


def grant_subscription(conn: sqlite3.Connection, *, user_id: str, plan_id: str, order_id: str) -> sqlite3.Row:
    plan = conn.execute(
        "SELECT * FROM billing_plans WHERE id=? AND is_active=1", (plan_id,)
    ).fetchone()
    if not plan:
        raise HTTPException(status_code=409, detail="Purchased subscription plan is no longer active.")
    timestamp = now_ts()
    active = conn.execute(
        """SELECT * FROM subscriptions WHERE user_id=? AND status='active' AND ends_at>?
           ORDER BY ends_at DESC LIMIT 1""",
        (user_id, timestamp),
    ).fetchone()
    if active:
        starts_at = active["starts_at"]
        ends_at = active["ends_at"] + plan["duration_days"] * 86400
    else:
        starts_at = timestamp
        ends_at = timestamp + plan["duration_days"] * 86400
    subscription_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO subscriptions(id,user_id,plan_id,order_id,starts_at,ends_at,status,created_at)
           VALUES(?,?,?,?,?,?,'active',?)""",
        (subscription_id, user_id, plan_id, order_id, starts_at, ends_at, timestamp),
    )
    return conn.execute("SELECT * FROM subscriptions WHERE id=?", (subscription_id,)).fetchone()


def settle_verified_order(order_id: str, provider_ref_id: str | None) -> tuple[sqlite3.Row, bool]:
    timestamp = now_ts()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM billing_orders WHERE id=?", (order_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Payment order not found.")
        if row["status"] == "paid":
            return row, False
        if row["status"] != "pending":
            raise HTTPException(status_code=409, detail="Payment order is not pending.")
        if row["expires_at"] <= timestamp:
            raise HTTPException(status_code=410, detail="Payment order has expired.")
        conn.execute(
            """UPDATE billing_orders SET status='paid',provider_ref_id=?,paid_at=?,updated_at=?
               WHERE id=? AND status='pending'""",
            (str(provider_ref_id)[:80] if provider_ref_id is not None else None,
             timestamp, timestamp, order_id),
        )
        if row["order_type"] == "wallet_topup":
            write_wallet_transaction(
                conn, user_id=row["user_id"], entry_type="credit",
                amount_rial=row["amount_rial"], reference_type="payment_order",
                reference_id=order_id, idempotency_key=f"payment:{order_id}",
                description="Wallet top-up via Zarinpal",
            )
        elif row["order_type"] == "subscription":
            grant_subscription(
                conn, user_id=row["user_id"], plan_id=row["plan_id"], order_id=order_id
            )
        paid = conn.execute("SELECT * FROM billing_orders WHERE id=?", (order_id,)).fetchone()
        return paid, True


@app.get("/health")
async def health():
    with db() as conn:
        conn.execute("SELECT 1")
    configured = bool(ZARINPAL_MERCHANT_ID and CALLBACK_URL)
    return {"service": "billing", "status": "ok", "version": SERVICE_VERSION,
            "payment_provider": "zarinpal", "payment_provider_configured": configured}


@app.get("/v1/plans")
async def list_plans():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM billing_plans WHERE is_active=1 ORDER BY duration_days"
        ).fetchall()
        return {"currency": "IRR", "currency_name": "Rial",
                "toman_conversion": "amount_rial / 10", "plans": [plan_view(row) for row in rows]}


@app.post("/v1/checkout", status_code=status.HTTP_201_CREATED)
async def checkout(
    payload: CheckoutRequest,
    user: dict = Depends(current_user),
    provider: ZarinpalProvider = Depends(get_payment_provider),
):
    with db() as conn:
        plan = conn.execute(
            "SELECT * FROM billing_plans WHERE id=? AND is_active=1", (payload.plan_id,)
        ).fetchone()
    if not plan:
        raise HTTPException(status_code=404, detail="Subscription plan not found.")
    return await create_gateway_order(
        user_id=user["id"], order_type="subscription", plan_id=plan["id"],
        amount_rial=plan["amount_rial"], idempotency_key=payload.idempotency_key,
        description=f"Appam {plan['name']}", provider=provider,
    )


@app.post("/v1/wallet/topups", status_code=status.HTTP_201_CREATED)
async def wallet_topup(
    payload: WalletTopupRequest,
    user: dict = Depends(current_user),
    provider: ZarinpalProvider = Depends(get_payment_provider),
):
    return await create_gateway_order(
        user_id=user["id"], order_type="wallet_topup", plan_id=None,
        amount_rial=payload.amount_rial, idempotency_key=payload.idempotency_key,
        description="Appam wallet top-up", provider=provider,
    )


@app.get("/v1/payments/{order_id}")
async def get_payment(order_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        row = owned_order(conn, order_id, user["id"])
        return {"order": order_view(row)}


@app.get("/v1/payments/zarinpal/callback")
async def zarinpal_callback(
    Authority: str = Query(min_length=10, max_length=100),
    Status: str = Query(min_length=2, max_length=20),
    provider: ZarinpalProvider = Depends(get_payment_provider),
):
    with db() as conn:
        row = conn.execute("SELECT * FROM billing_orders WHERE authority=?", (Authority,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Payment authority was not found.")
    if row["status"] == "paid":
        redirect = callback_redirect("success", row["id"], row["provider_ref_id"])
        if redirect:
            return redirect
        return {"status": "paid", "order_id": row["id"], "provider_ref_id": row["provider_ref_id"],
                "already_processed": True}
    if row["status"] != "pending":
        raise HTTPException(status_code=409, detail="Payment order is not pending.")
    if Status.upper() != "OK":
        redirect = callback_redirect("failed", row["id"])
        if redirect:
            return redirect
        return {"status": "not_paid", "order_id": row["id"], "message": "Payment was not completed."}
    try:
        verification = await provider.verify_payment(
            amount_rial=row["amount_rial"], authority=Authority
        )
    except PaymentProviderError as exc:
        raise HTTPException(status_code=502, detail="Payment verification is temporarily unavailable.") from exc
    if verification["code"] not in (100, 101):
        raise HTTPException(status_code=402, detail="Payment could not be verified.")
    paid, changed = settle_verified_order(row["id"], verification.get("ref_id"))
    redirect = callback_redirect("success", paid["id"], paid["provider_ref_id"])
    if redirect:
        return redirect
    return {"status": paid["status"], "order_id": paid["id"],
            "provider_ref_id": paid["provider_ref_id"], "already_processed": not changed}


@app.get("/v1/subscriptions/me")
async def my_subscriptions(user: dict = Depends(current_user)):
    timestamp = now_ts()
    with db() as conn:
        rows = conn.execute(
            """SELECT s.*,p.name AS plan_name,p.duration_days
               FROM subscriptions s JOIN billing_plans p ON p.id=s.plan_id
               WHERE s.user_id=? ORDER BY s.created_at DESC LIMIT 50""",
            (user["id"],),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["effective_status"] = (
                "active" if row["status"] == "active" and row["ends_at"] > timestamp
                and row["starts_at"] <= timestamp else "expired"
            )
            items.append(item)
        active = next((item for item in items if item["effective_status"] == "active"), None)
        return {"active_subscription": active, "items": items}


@app.get("/v1/wallet")
async def wallet(user: dict = Depends(current_user)):
    with db() as conn:
        account = ensure_wallet(conn, user["id"])
        return {"wallet": {"balance_rial": account["balance_rial"],
                           "balance_toman": account["balance_rial"] // 10,
                           "currency": "IRR"}}


@app.get("/v1/wallet/transactions")
async def wallet_transactions(
    user: dict = Depends(current_user),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    with db() as conn:
        rows = conn.execute(
            """SELECT id,entry_type,amount_rial,balance_after_rial,reference_type,
                      reference_id,description,created_at
               FROM wallet_transactions WHERE user_id=?
               ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?""",
            (user["id"], limit, offset),
        ).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM wallet_transactions WHERE user_id=?", (user["id"],)
        ).fetchone()["n"]
        return {"items": [dict(row) for row in rows], "total": total,
                "limit": limit, "offset": offset}


@app.post("/v1/wallet/checkout", status_code=status.HTTP_201_CREATED)
async def checkout_with_wallet(
    payload: CheckoutRequest,
    user: dict = Depends(current_user),
):
    timestamp = now_ts()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = conn.execute(
            "SELECT * FROM billing_plans WHERE id=? AND is_active=1", (payload.plan_id,)
        ).fetchone()
        if not plan:
            raise HTTPException(status_code=404, detail="Subscription plan not found.")
        existing = conn.execute(
            "SELECT * FROM billing_orders WHERE user_id=? AND idempotency_key=?",
            (user["id"], payload.idempotency_key),
        ).fetchone()
        if existing:
            if existing["order_type"] != "subscription" or existing["plan_id"] != plan["id"]:
                raise HTTPException(status_code=409, detail="Idempotency key was already used for a different purchase.")
            return {"order": order_view(existing), "replayed": True}
        account = ensure_wallet(conn, user["id"])
        if account["balance_rial"] < plan["amount_rial"]:
            raise HTTPException(status_code=402, detail="Insufficient wallet balance.")
        order_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO billing_orders
               (id,user_id,order_type,plan_id,amount_rial,currency,status,provider,idempotency_key,
                created_at,updated_at,expires_at,paid_at)
               VALUES(?,?, 'subscription',?,?,'IRR','paid','wallet',?,?,?,?,?)""",
            (order_id, user["id"], plan["id"], plan["amount_rial"], payload.idempotency_key,
             timestamp, timestamp, timestamp, timestamp),
        )
        write_wallet_transaction(
            conn, user_id=user["id"], entry_type="debit", amount_rial=plan["amount_rial"],
            reference_type="payment_order", reference_id=order_id,
            idempotency_key=f"wallet-checkout:{order_id}",
            description=f"Purchase {plan['name']} subscription",
        )
        grant_subscription(conn, user_id=user["id"], plan_id=plan["id"], order_id=order_id)
        saved = conn.execute("SELECT * FROM billing_orders WHERE id=?", (order_id,)).fetchone()
        return {"order": order_view(saved), "replayed": False}


class AdminPlanUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    amount_rial: int = Field(gt=0, le=10_000_000_000)
    duration_days: int = Field(gt=0, le=3650)
    is_active: bool


def verify_admin_internal(token: str | None) -> None:
    if not token or not hmac.compare_digest(token, ADMIN_INTERNAL_TOKEN):
        raise HTTPException(status_code=401, detail="Internal service authentication required.")


@app.get("/internal/plans")
async def admin_list_plans(
    token: str | None = Header(default=None, alias="X-Appam-Internal-Token"),
):
    verify_admin_internal(token)
    with db() as conn:
        rows = conn.execute("SELECT * FROM billing_plans ORDER BY duration_days,id").fetchall()
        return {"currency": "IRR", "plans": [plan_view(row) for row in rows]}


@app.put("/internal/plans/{plan_id}")
async def admin_update_plan(
    plan_id: str,
    payload: AdminPlanUpdate,
    token: str | None = Header(default=None, alias="X-Appam-Internal-Token"),
):
    verify_admin_internal(token)
    with db() as conn:
        changed = conn.execute(
            """UPDATE billing_plans
               SET name=?,amount_rial=?,duration_days=?,is_active=?,updated_at=?
               WHERE id=?""",
            (payload.name, payload.amount_rial, payload.duration_days,
             int(payload.is_active), now_ts(), plan_id),
        )
        if changed.rowcount != 1:
            raise HTTPException(status_code=404, detail="Subscription plan not found.")
        row = conn.execute("SELECT * FROM billing_plans WHERE id=?", (plan_id,)).fetchone()
        return {"plan": plan_view(row)}
