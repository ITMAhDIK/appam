"""End-to-end signed Identity JWT checks through Gateway into the real Billing API."""
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import jwt
from fastapi.testclient import TestClient

import app as gateway


BACKEND_DIR = Path(__file__).resolve().parents[2]
BILLING_DIR = BACKEND_DIR / "billing"
IDENTITY_DIR = BACKEND_DIR / "identity"
for service_dir in (BILLING_DIR, IDENTITY_DIR):
    if str(service_dir) not in sys.path:
        sys.path.insert(0, str(service_dir))


def load_service_module(module_name: str, app_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, app_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


identity = load_service_module("appam_identity_token_issuer_test", IDENTITY_DIR / "app.py")
billing = load_service_module("appam_billing_auth_proxy_test", BILLING_DIR / "app.py")

IDENTITY_TEST_SECRET = "identity-shared-secret-for-gateway-billing-tests-2026"


def signed_identity_access_token(user_id: str) -> str:
    # Call the real Identity service's token issuer rather than constructing a dummy JWT.
    identity.JWT_SECRET = IDENTITY_TEST_SECRET
    billing.JWT_SECRET = IDENTITY_TEST_SECRET
    return identity.issue_access_token({"id": user_id}, ["user"])


class UpstreamResponse:
    def __init__(self, response):
        self.status_code = response.status_code
        self.headers = dict(response.headers)
        self.content = response.content

    async def aiter_raw(self):
        yield self.content

    async def aclose(self):
        return None


class BillingInProcessAsyncClient:
    """Keep the real Gateway proxy and Billing FastAPI app; bridge only HTTP transport."""

    requests = []

    def __init__(self, *args, **kwargs):
        self.billing_client = TestClient(billing.app)

    def build_request(self, method, url, **kwargs):
        return SimpleNamespace(method=method, url=gateway.httpx.URL(url), kwargs=kwargs)

    async def send(self, request, stream=True):
        self.requests.append(request)
        params = request.kwargs.get("params")
        response = self.billing_client.request(
            request.method,
            request.url.path,
            params=params,
            headers=request.kwargs.get("headers"),
            content=request.kwargs.get("content"),
            follow_redirects=False,
        )
        return UpstreamResponse(response)

    async def aclose(self):
        self.billing_client.close()


def test_real_identity_access_jwt_passes_gateway_and_is_verified_by_billing(monkeypatch, tmp_path):
    monkeypatch.setattr(identity, "JWT_SECRET", IDENTITY_TEST_SECRET)
    monkeypatch.setattr(billing, "JWT_SECRET", IDENTITY_TEST_SECRET)
    monkeypatch.setattr(billing, "DATABASE_PATH", str(tmp_path / "billing.sqlite3"))
    billing.init_db()
    monkeypatch.setattr(gateway, "ROUTES", {**gateway.ROUTES, "billing": "http://billing-in-process:8004"})
    monkeypatch.setattr(gateway.httpx, "AsyncClient", BillingInProcessAsyncClient)
    BillingInProcessAsyncClient.requests = []

    token = signed_identity_access_token("identity-user-42")
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(gateway.app) as public_client:
        health = public_client.get("/api/billing/health")
        assert health.status_code == 200
        assert health.json()["service"] == "billing"

        wallet = public_client.get("/api/billing/v1/wallet", headers=headers)
        assert wallet.status_code == 200
        assert wallet.json()["wallet"]["balance_rial"] == 0
        with billing.db() as conn:
            owner = conn.execute(
                "SELECT user_id FROM wallet_accounts"
            ).fetchone()["user_id"]
        assert owner == "identity-user-42"

        subscription = public_client.get("/api/billing/v1/subscriptions/me", headers=headers)
        assert subscription.status_code == 200
        assert subscription.json()["active_subscription"] is None

        # This is a protected write route as well; the valid Identity token must
        # reach Billing even though the wallet has insufficient funds.
        wallet_checkout = public_client.post(
            "/api/billing/v1/wallet/checkout",
            headers=headers,
            json={"plan_id": "pro-monthly", "idempotency_key": "gateway-auth-wallet-checkout-0001"},
        )
        assert wallet_checkout.status_code == 402

        transactions = public_client.get(
            "/api/billing/v1/wallet/transactions?limit=10", headers=headers
        )
        assert transactions.status_code == 200
        assert transactions.json()["total"] == 0

    forwarded = [
        item.kwargs["headers"].get("authorization")
        for item in BillingInProcessAsyncClient.requests
        if item.kwargs.get("headers", {}).get("authorization")
    ]
    assert forwarded
    assert all(value == f"Bearer {token}" for value in forwarded)


def test_billing_rejects_missing_or_expired_identity_token_through_gateway(monkeypatch, tmp_path):
    monkeypatch.setattr(identity, "JWT_SECRET", IDENTITY_TEST_SECRET)
    monkeypatch.setattr(billing, "JWT_SECRET", IDENTITY_TEST_SECRET)
    monkeypatch.setattr(billing, "DATABASE_PATH", str(tmp_path / "billing-auth.sqlite3"))
    billing.init_db()
    monkeypatch.setattr(gateway, "ROUTES", {**gateway.ROUTES, "billing": "http://billing-in-process:8004"})
    monkeypatch.setattr(gateway.httpx, "AsyncClient", BillingInProcessAsyncClient)

    now = int(time.time())
    expired = jwt.encode(
        {
            "sub": "identity-user-42",
            "roles": ["user"],
            "iss": "appam-identity",
            "iat": now - 60,
            "exp": now - 10,
            "type": "access",
        },
        IDENTITY_TEST_SECRET,
        algorithm=identity.JWT_ALGORITHM,
    )
    with TestClient(gateway.app) as public_client:
        missing = public_client.get("/api/billing/v1/wallet")
        expired_response = public_client.get(
            "/api/billing/v1/wallet",
            headers={"Authorization": f"Bearer {expired}"},
        )

    assert missing.status_code == 401
    assert expired_response.status_code == 401
