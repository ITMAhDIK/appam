"""Real PostgreSQL adapter integration tests. Run with IDENTITY_DATABASE_URL set."""
import os
import uuid

import pytest
from fastapi.testclient import TestClient


@pytest.mark.skipif(not os.getenv("IDENTITY_DATABASE_URL"), reason="PostgreSQL DSN is not configured")
def test_postgresql_signup_verification_login_refresh_and_password_reset():
    import app as identity

    with TestClient(identity.app) as client:
        connection = identity.connect()
        try:
            assert connection.is_postgres is True
            connection.execute("SELECT 1")
        finally:
            connection.close()

        contact = f"postgres-{uuid.uuid4().hex}@example.com"
        signup = client.post("/v1/auth/signup", json={
            "phone_or_email": contact,
            "password": "StrongPass123",
        })
        assert signup.status_code == 201
        signup_data = signup.json()
        assert "development_verification_code" in signup_data

        verified = client.post("/v1/auth/verify", json={
            "challenge_id": signup_data["challenge_id"],
            "code": signup_data["development_verification_code"],
        })
        assert verified.status_code == 200
        session = verified.json()
        access = session["access_token"]
        refresh = session["refresh_token"]

        me = client.get("/v1/auth/me", headers={"Authorization": "Bearer " + access})
        assert me.status_code == 200
        assert me.json()["user"]["contact"] == contact

        login = client.post("/v1/auth/login", json={
            "phone_or_email": contact,
            "password": "StrongPass123",
        })
        assert login.status_code == 200

        rotated = client.post("/v1/auth/refresh", json={"refresh_token": refresh})
        assert rotated.status_code == 200
        new_refresh = rotated.json()["refresh_token"]
        assert new_refresh != refresh
        assert client.post("/v1/auth/refresh", json={"refresh_token": refresh}).status_code == 401

        reset_request = client.post("/v1/auth/password-reset/request", json={
            "phone_or_email": contact,
        })
        assert reset_request.status_code == 202
        reset_data = reset_request.json()
        assert reset_data["challenge_id"]
        assert "development_verification_code" in reset_data

        reset = client.post("/v1/auth/password-reset/confirm", json={
            "challenge_id": reset_data["challenge_id"],
            "code": reset_data["development_verification_code"],
            "new_password": "Replacement456",
        })
        assert reset.status_code == 200
        assert reset.json()["sessions_revoked"] is True

        assert client.post("/v1/auth/refresh", json={"refresh_token": new_refresh}).status_code == 401
        assert client.post("/v1/auth/login", json={
            "phone_or_email": contact,
            "password": "Replacement456",
        }).status_code == 200

        with identity.db() as conn:
            persisted = conn.execute("SELECT contact FROM users WHERE contact=?", (contact,)).fetchone()
            assert persisted["contact"] == contact
