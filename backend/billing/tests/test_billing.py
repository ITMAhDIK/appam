import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

import app as billing
from providers import PaymentProviderError, ZarinpalProvider

SECRET = "billing-tests-secret-with-more-than-32-characters"


class FakeProvider:
    name = "fake"
    is_configured = True

    def __init__(self):
        self.created = []
        self.verified = []
        self.verify_code = 100
        self.create_error = False

    async def create_payment(self, *, amount_rial, description, metadata=None):
        self.created.append({"amount_rial": amount_rial, "description": description, "metadata": metadata})
        if self.create_error:
            raise PaymentProviderError("provider unavailable", "temporary")
        return {"authority": f"AUTHORITY-{len(self.created):08d}", "payment_url": "https://gateway.test/pay"}

    async def verify_payment(self, *, amount_rial, authority):
        self.verified.append({"amount_rial": amount_rial, "authority": authority})
        if self.verify_code not in (100, 101):
            raise PaymentProviderError("verification failed", self.verify_code)
        return {"code": self.verify_code, "ref_id": 987654321}


def token(user_id="user-1"):
    value = jwt.encode({
        "sub": user_id, "iss": "appam-identity", "iat": int(time.time()),
        "exp": int(time.time()) + 900, "type": "access", "roles": ["user"],
    }, SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(billing, "DATABASE_PATH", str(tmp_path / "billing.sqlite3"))
    monkeypatch.setattr(billing, "JWT_SECRET", SECRET)
    monkeypatch.setattr(billing, "CALLBACK_URL", "https://app.example.test/api/billing/v1/payments/zarinpal/callback")
    provider = FakeProvider()

    async def override_provider():
        return provider

    billing.app.dependency_overrides[billing.get_payment_provider] = lambda: provider
    billing.init_db()
    with TestClient(billing.app) as test_client:
        yield test_client, provider
    billing.app.dependency_overrides.clear()


def checkout(client, key="subscription-order-0001", plan="pro-monthly", headers=None):
    return client.post("/v1/checkout", headers=headers or token(),
                       json={"plan_id": plan, "idempotency_key": key})


def callback(client, authority, status="OK"):
    return client.get("/v1/payments/zarinpal/callback",
                      params={"Authority": authority, "Status": status})


def test_plans_are_rial_priced_and_convert_to_toman(client):
    c, _ = client
    data = c.get("/v1/plans").json()
    assert data["currency"] == "IRR"
    plans = {p["id"]: p for p in data["plans"]}
    assert plans["pro-monthly"]["amount_rial"] == 8_990_000
    assert plans["pro-monthly"]["amount_toman"] == 899_000
    assert plans["pro-quarterly"]["amount_rial"] == 24_990_000
    assert plans["pro-quarterly"]["duration_days"] == 90


def test_checkout_requires_auth_and_never_accepts_client_amount(client):
    c, provider = client
    assert c.post("/v1/checkout", json={"plan_id": "pro-monthly",
        "idempotency_key": "subscription-order-0001"}).status_code == 401
    response = c.post("/v1/checkout", headers=token(), json={
        "plan_id": "pro-monthly", "amount_rial": 1,
        "idempotency_key": "subscription-order-0001",
    })
    assert response.status_code == 201
    assert response.json()["order"]["amount_rial"] == 8_990_000
    assert provider.created[-1]["amount_rial"] == 8_990_000


def test_checkout_is_idempotent_and_key_cannot_be_reused_for_another_plan(client):
    c, provider = client
    first = checkout(c)
    again = checkout(c)
    assert first.status_code == again.status_code == 201
    assert first.json()["order"]["id"] == again.json()["order"]["id"]
    assert again.json()["replayed"] is True
    assert len(provider.created) == 1
    conflict = checkout(c, plan="pro-quarterly")
    assert conflict.status_code == 409


def test_checkout_provider_failure_marks_order_failed(client):
    c, provider = client
    provider.create_error = True
    response = checkout(c)
    assert response.status_code == 502
    with billing.db() as conn:
        row = conn.execute("SELECT status FROM billing_orders").fetchone()
    assert row["status"] == "failed"


def test_unknown_plan_is_rejected(client):
    c, provider = client
    response = checkout(c, plan="gold-yearly")
    assert response.status_code == 404
    assert provider.created == []


def test_callback_verifies_and_activates_subscription(client):
    c, provider = client
    order = checkout(c).json()["order"]
    result = callback(c, "AUTHORITY-00000001")
    assert result.status_code == 200
    assert result.json()["status"] == "paid"
    assert provider.verified == [{"amount_rial": 8_990_000, "authority": "AUTHORITY-00000001"}]
    active = c.get("/v1/subscriptions/me", headers=token()).json()["active_subscription"]
    assert active["plan_id"] == "pro-monthly"
    assert active["effective_status"] == "active"


def test_duplicate_callback_does_not_duplicate_subscription(client):
    c, provider = client
    checkout(c)
    first = callback(c, "AUTHORITY-00000001")
    second = callback(c, "AUTHORITY-00000001")
    assert first.status_code == second.status_code == 200
    assert second.json()["already_processed"] is True
    with billing.db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM subscriptions").fetchone()["n"] == 1
    assert len(provider.verified) == 1


def test_callback_nok_does_not_grant_entitlement(client):
    c, provider = client
    checkout(c)
    response = callback(c, "AUTHORITY-00000001", status="NOK")
    assert response.status_code == 200 and response.json()["status"] == "not_paid"
    assert c.get("/v1/subscriptions/me", headers=token()).json()["active_subscription"] is None
    assert provider.verified == []


def test_callback_redirects_only_to_configured_server_return_url(client, monkeypatch):
    c, _ = client
    checkout(c)
    monkeypatch.setattr(billing, "BILLING_RETURN_URL", "https://app.example.test/billing.html?from=checkout")
    response = c.get(
        "/v1/payments/zarinpal/callback",
        params={"Authority": "AUTHORITY-00000001", "Status": "OK"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("https://app.example.test/billing.html?")
    assert "payment=success" in response.headers["location"]
    assert "order_id=" in response.headers["location"]


def test_unknown_authority_and_owner_scoped_order_read(client):
    c, _ = client
    assert callback(c, "UNKNOWN-AUTHORITY-00000").status_code == 404
    order = checkout(c).json()["order"]
    assert c.get(f"/v1/payments/{order['id']}", headers=token("user-2")).status_code == 404
    assert c.get(f"/v1/payments/{order['id']}", headers=token()).status_code == 200


def test_wallet_topup_callback_credits_ledger_once(client):
    c, provider = client
    topup = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 2_000_000, "idempotency_key": "wallet-topup-order-0001",
    })
    assert topup.status_code == 201
    assert topup.json()["order"]["type"] == "wallet_topup"
    result = callback(c, "AUTHORITY-00000001")
    assert result.status_code == 200
    assert c.get("/v1/wallet", headers=token()).json()["wallet"]["balance_rial"] == 2_000_000
    duplicate = callback(c, "AUTHORITY-00000001")
    assert duplicate.status_code == 200
    assert c.get("/v1/wallet", headers=token()).json()["wallet"]["balance_rial"] == 2_000_000
    ledger = c.get("/v1/wallet/transactions", headers=token()).json()
    assert ledger["total"] == 1
    assert ledger["items"][0]["entry_type"] == "credit"


def test_wallet_topup_limits_and_idempotency_conflict(client):
    c, provider = client
    too_small = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 999, "idempotency_key": "wallet-topup-order-0001"})
    assert too_small.status_code == 422
    first = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 100_000, "idempotency_key": "wallet-topup-order-0001"})
    replay = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 100_000, "idempotency_key": "wallet-topup-order-0001"})
    conflict = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 200_000, "idempotency_key": "wallet-topup-order-0001"})
    assert first.status_code == replay.status_code == 201
    assert replay.json()["replayed"] is True
    assert conflict.status_code == 409
    assert len(provider.created) == 1


def test_subscription_can_be_paid_from_wallet_and_ledger_debits_exact_price(client):
    c, _ = client
    topup = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 10_000_000, "idempotency_key": "wallet-topup-order-0001"})
    assert topup.status_code == 201
    callback(c, "AUTHORITY-00000001")
    purchase = c.post("/v1/wallet/checkout", headers=token(), json={
        "plan_id": "pro-monthly", "idempotency_key": "wallet-subscribe-order-0001"})
    assert purchase.status_code == 201
    assert purchase.json()["order"]["status"] == "paid"
    wallet = c.get("/v1/wallet", headers=token()).json()["wallet"]
    assert wallet["balance_rial"] == 1_010_000
    txs = c.get("/v1/wallet/transactions", headers=token()).json()
    assert txs["total"] == 2
    assert {item["entry_type"] for item in txs["items"]} == {"credit", "debit"}


def test_wallet_checkout_rejects_insufficient_balance_and_is_idempotent(client):
    c, _ = client
    body = {"plan_id": "pro-monthly", "idempotency_key": "wallet-subscribe-order-0001"}
    assert c.post("/v1/wallet/checkout", headers=token(), json=body).status_code == 402
    topup = c.post("/v1/wallet/topups", headers=token(), json={
        "amount_rial": 10_000_000, "idempotency_key": "wallet-topup-order-0001"})
    callback(c, "AUTHORITY-00000001")
    first = c.post("/v1/wallet/checkout", headers=token(), json=body)
    second = c.post("/v1/wallet/checkout", headers=token(), json=body)
    assert first.status_code == second.status_code == 201
    assert first.json()["order"]["id"] == second.json()["order"]["id"]
    assert second.json()["replayed"] is True


def test_subscription_duration_extends_from_current_expiry(client, monkeypatch):
    c, _ = client
    start = billing.now_ts()
    checkout(c, key="subscription-order-monthly-0001")
    callback(c, "AUTHORITY-00000001")
    monthly = c.get("/v1/subscriptions/me", headers=token()).json()["active_subscription"]
    first_end = monthly["ends_at"]
    checkout(c, key="subscription-order-quarterly-0001", plan="pro-quarterly")
    callback(c, "AUTHORITY-00000002")
    subscriptions = c.get("/v1/subscriptions/me", headers=token()).json()
    assert subscriptions["active_subscription"]["ends_at"] == first_end + 90 * 86400
    assert subscriptions["active_subscription"]["starts_at"] >= start


def test_verification_failure_does_not_grant_subscription(client):
    c, provider = client
    checkout(c)
    provider.verify_code = -1
    response = callback(c, "AUTHORITY-00000001")
    assert response.status_code == 502
    assert c.get("/v1/subscriptions/me", headers=token()).json()["active_subscription"] is None
    assert c.get("/v1/payments/invalid-order", headers=token()).status_code == 404


def test_unconfigured_provider_fails_closed(client, monkeypatch):
    c, _ = client
    billing.ZARINPAL_MERCHANT_ID = ""
    billing.app.dependency_overrides.pop(billing.get_payment_provider, None)
    response = checkout(c)
    assert response.status_code == 503



def test_admin_can_update_plan_price_only_with_internal_token(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(billing, "ADMIN_INTERNAL_TOKEN", "billing-admin-internal-token")
    headers = {"X-Appam-Internal-Token": "billing-admin-internal-token"}
    assert c.get("/internal/plans").status_code == 401
    before = c.get("/v1/plans").json()["plans"]
    monthly = next(item for item in before if item["id"] == "pro-monthly")
    changed = c.put("/internal/plans/pro-monthly", headers=headers, json={
        "name": "Pro ماهانه به‌روزشده",
        "amount_rial": 9_100_000,
        "duration_days": 31,
        "is_active": True,
    })
    assert changed.status_code == 200
    assert changed.json()["plan"]["amount_rial"] == 9_100_000
    assert c.get("/v1/plans").json()["plans"][0]["amount_rial"] in (9_100_000, monthly["amount_rial"])
    assert c.put("/internal/plans/pro-monthly", headers=headers, json={
        "name": "Bad price", "amount_rial": -1, "duration_days": 30,
        "is_active": True,
    }).status_code == 422
    assert c.put("/internal/plans/no-such-plan", headers=headers, json={
        "name": "Unknown", "amount_rial": 1_000, "duration_days": 1,
        "is_active": True,
    }).status_code == 404
