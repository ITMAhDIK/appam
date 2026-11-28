"""End-to-end browser-facing auth test through the public API Gateway.

The Gateway is exercised as an ASGI app, while the real Identity FastAPI app backs
its upstream route. No mocks are used for credential storage or auth endpoints.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def gateway_identity_client(tmp_path, monkeypatch):
    database_path = tmp_path / "gateway-identity.sqlite3"
    monkeypatch.delenv("IDENTITY_DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("IDENTITY_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("IDENTITY_JWT_SECRET", "gateway-integration-test-secret-at-least-32")
    monkeypatch.setenv("IDENTITY_OTP_PEPPER", "gateway-integration-test-otp-pepper-at-least-32")

    import app as identity
    import security_routes

    identity.DATABASE_PATH = str(database_path)
    identity.APP_ENV = "test"
    identity.JWT_SECRET = "gateway-integration-test-secret-at-least-32"
    identity.OTP_PEPPER = "gateway-integration-test-otp-pepper-at-least-32"
    security_routes.DB_PATH = str(database_path)
    security_routes.PEPPER = identity.OTP_PEPPER
    identity.init_db()

    gateway_path = Path(__file__).resolve().parents[2] / "gateway" / "app.py"
    spec = importlib.util.spec_from_file_location("appam_gateway_for_identity_test", gateway_path)
    gateway = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(gateway)

    gateway.ROUTES["identity"] = "http://identity.test:8001"
    real_async_client = httpx.AsyncClient

    class InProcessUpstreamClient:
        def __init__(self, *args, **kwargs):
            self.clients = []

        def build_request(self, method, url, **kwargs):
            return httpx.Request(method, url, **kwargs)

        async def send(self, request, stream=True):
            if request.url.host != "identity.test":
                raise AssertionError(f"Unexpected upstream host: {request.url.host}")
            client = real_async_client(
                transport=httpx.ASGITransport(app=identity.app),
                base_url="http://identity.test:8001",
            )
            self.clients.append(client)
            return await client.send(request, stream=stream)

        async def aclose(self):
            for client in self.clients:
                await client.aclose()

    monkeypatch.setattr(gateway.httpx, "AsyncClient", InProcessUpstreamClient)
    with TestClient(gateway.app) as client:
        yield client, identity


def test_signup_verify_login_me_and_logout_through_public_gateway(gateway_identity_client):
    client, identity = gateway_identity_client
    contact = "gateway-flow@example.com"

    signup = client.post(
        "/api/identity/v1/auth/signup",
        json={"phone_or_email": contact, "password": "StrongPass123"},
    )
    assert signup.status_code == 201
    signup_data = signup.json()
    assert signup_data["verification_required"] is True
    assert signup_data["challenge_id"]
    assert signup_data["development_verification_code"]

    verified = client.post(
        "/api/identity/v1/auth/verify",
        json={
            "challenge_id": signup_data["challenge_id"],
            "code": signup_data["development_verification_code"],
        },
    )
    assert verified.status_code == 200
    session = verified.json()
    assert session["user"]["contact"] == contact
    assert session["user"]["is_verified"] is True
    assert session["access_token"]
    assert session["refresh_token"]

    me = client.get(
        "/api/identity/v1/auth/me",
        headers={"Authorization": "Bearer " + session["access_token"]},
    )
    assert me.status_code == 200
    assert me.json()["user"]["id"] == session["user"]["id"]

    login = client.post(
        "/api/identity/v1/auth/login",
        json={"phone_or_email": contact, "password": "StrongPass123"},
    )
    assert login.status_code == 200
    login_session = login.json()

    logout = client.post(
        "/api/identity/v1/auth/logout",
        json={"refresh_token": login_session["refresh_token"]},
    )
    assert logout.status_code == 204

    replay = client.post(
        "/api/identity/v1/auth/refresh",
        json={"refresh_token": login_session["refresh_token"]},
    )
    assert replay.status_code == 401

    with identity.db() as conn:
        persisted = conn.execute(
            "SELECT contact,is_verified FROM users WHERE id=?",
            (session["user"]["id"],),
        ).fetchone()
        assert persisted["contact"] == contact
        assert persisted["is_verified"] == 1
