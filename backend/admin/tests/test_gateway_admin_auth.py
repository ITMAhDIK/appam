"""Real Identity -> Gateway -> Admin integration for administrator authorization."""
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[3]
IDENTITY_DIR = ROOT / "backend" / "identity"
ADMIN_DIR = ROOT / "backend" / "admin"
GATEWAY_DIR = ROOT / "backend" / "gateway"

for directory in (IDENTITY_DIR, ADMIN_DIR, GATEWAY_DIR):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

REAL_ASYNC_CLIENT = httpx.AsyncClient
REAL_ASGI_TRANSPORT = httpx.ASGITransport


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def admin_gateway_stack(tmp_path, monkeypatch):
    identity = load_module("appam_identity_admin_gateway_test", IDENTITY_DIR / "app.py")
    admin = load_module("appam_admin_gateway_test", ADMIN_DIR / "app.py")
    gateway = load_module("appam_gateway_admin_integration_test", GATEWAY_DIR / "app.py")

    secret = "appam-admin-gateway-identity-integration-secret-2026"
    identity.IDENTITY_DATABASE_URL = ""
    identity.DATABASE_PATH = str(tmp_path / "identity.sqlite3")
    identity.JWT_SECRET = secret
    identity.init_db()

    users = {
        "admin-user-42": ("admin@appam.test", ["admin", "user"]),
        "regular-user-7": ("user@appam.test", ["user"]),
    }
    issued = {}
    with identity.db() as conn:
        for user_id, (contact, roles) in users.items():
            now = int(time.time())
            conn.execute(
                "INSERT INTO users(id,contact_type,contact,password_hash,is_verified,is_active,created_at,updated_at) "
                "VALUES(?,?,?,?,1,1,?,?)",
                (user_id, "email", contact, "not-used-in-this-auth-test", now, now),
            )
            for role in roles:
                role_id = conn.execute("SELECT id FROM roles WHERE name=?", (role,)).fetchone()["id"]
                conn.execute(
                    "INSERT INTO user_roles(user_id,role_id) VALUES(?,?)",
                    (user_id, role_id),
                )
            user_row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            issued[user_id] = identity.issue_access_token(user_row, roles)

    admin.DATABASE_PATH = str(tmp_path / "admin.sqlite3")
    admin.IDENTITY_URL = "http://identity.test:8001"
    admin.init_db()
    gateway.ROUTES = {**gateway.ROUTES, "admin": "http://admin.test:8007"}

    identity_checks: list[dict] = []

    async def real_identity_request(base_url, method, path, *, headers=None,
                                     params=None, json_body=None):
        identity_checks.append({
            "base_url": base_url,
            "method": method,
            "path": path,
            "authorization": (headers or {}).get("Authorization"),
        })
        async with REAL_ASYNC_CLIENT(
            transport=REAL_ASGI_TRANSPORT(app=identity.app),
            base_url=base_url,
        ) as client:
            return await client.request(
                method, path, headers=headers, params=params, json=json_body
            )

    monkeypatch.setattr(admin, "service_request", real_identity_request)

    class AdminInProcessAsyncClient:
        """Preserve the real Gateway proxy and Admin/Identity apps; replace only network transport."""

        def __init__(self, *args, **kwargs):
            self.clients = []

        def build_request(self, method, url, **kwargs):
            return httpx.Request(method, url, **kwargs)

        async def send(self, request, stream=True):
            upstream = REAL_ASYNC_CLIENT(
                transport=REAL_ASGI_TRANSPORT(app=admin.app),
                base_url=f"{request.url.scheme}://{request.url.netloc}",
            )
            self.clients.append(upstream)
            return await upstream.send(request, stream=stream)

        async def aclose(self):
            for client in self.clients:
                await client.aclose()

    monkeypatch.setattr(gateway.httpx, "AsyncClient", AdminInProcessAsyncClient)

    with TestClient(gateway.app) as public_gateway:
        yield {
            "client": public_gateway,
            "identity": identity,
            "admin": admin,
            "tokens": issued,
            "identity_checks": identity_checks,
            "secret": secret,
        }


def test_real_identity_admin_token_is_forwarded_by_gateway_and_authorized_by_admin(admin_gateway_stack):
    stack = admin_gateway_stack
    response = stack["client"].get(
        "/api/admin/v1/models",
        headers={"Authorization": f"Bearer {stack['tokens']['admin-user-42']}"},
    )

    assert response.status_code == 200
    assert response.json() == {"items": []}
    assert stack["identity_checks"] == [{
        "base_url": "http://identity.test:8001",
        "method": "GET",
        "path": "/v1/auth/me",
        "authorization": f"Bearer {stack['tokens']['admin-user-42']}",
    }]


def test_admin_backend_rejects_missing_expired_and_non_admin_tokens_through_gateway(admin_gateway_stack):
    stack = admin_gateway_stack
    missing = stack["client"].get("/api/admin/v1/models")
    regular = stack["client"].get(
        "/api/admin/v1/models",
        headers={"Authorization": f"Bearer {stack['tokens']['regular-user-7']}"},
    )
    now = int(time.time())
    expired_token = jwt.encode(
        {
            "sub": "admin-user-42",
            "roles": ["admin", "user"],
            "iss": "appam-identity",
            "iat": now - 120,
            "exp": now - 1,
            "jti": "expired-admin-integration-token",
            "type": "access",
        },
        stack["secret"],
        algorithm=stack["identity"].JWT_ALGORITHM,
    )
    expired = stack["client"].get(
        "/api/admin/v1/models",
        headers={"Authorization": f"Bearer {expired_token}"},
    )

    assert missing.status_code == 401
    assert regular.status_code == 403
    assert expired.status_code == 401


def test_admin_role_is_rechecked_from_identity_on_every_gateway_request(admin_gateway_stack):
    stack = admin_gateway_stack
    token = stack["tokens"]["admin-user-42"]
    headers = {"Authorization": f"Bearer {token}"}

    allowed = stack["client"].get("/api/admin/v1/models", headers=headers)
    assert allowed.status_code == 200

    # The signed JWT still contains the old admin role, but Identity is the
    # source of truth and the Admin service must deny access after revocation.
    with stack["identity"].db() as conn:
        admin_role_id = conn.execute(
            "SELECT id FROM roles WHERE name='admin'"
        ).fetchone()["id"]
        conn.execute(
            "DELETE FROM user_roles WHERE user_id=? AND role_id=?",
            ("admin-user-42", admin_role_id),
        )

    revoked = stack["client"].get("/api/admin/v1/models", headers=headers)
    assert revoked.status_code == 403
