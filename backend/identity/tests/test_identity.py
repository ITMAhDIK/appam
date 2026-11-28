import importlib
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "identity-test.sqlite3"
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("IDENTITY_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("IDENTITY_JWT_SECRET", "test-secret-with-at-least-32-characters-long")
    import app as identity
    identity.DATABASE_PATH = str(db_path)
    identity.APP_ENV = "test"
    identity.JWT_SECRET = "test-secret-with-at-least-32-characters-long"
    identity.init_db()
    with TestClient(identity.app) as test_client:
        yield test_client, identity


def signup_and_verify(client, contact="test@example.com"):
    response = client.post("/v1/auth/signup", json={
        "phone_or_email": contact, "password": "StrongPass123"
    })
    assert response.status_code == 201
    data = response.json()
    verify = client.post("/v1/auth/verify", json={
        "challenge_id": data["challenge_id"],
        "code": data["development_verification_code"],
    })
    assert verify.status_code == 200
    return verify.json()


def test_health(client):
    c, _ = client
    assert c.get("/health").json()["status"] == "ok"


def test_signup_verification_and_me(client):
    c, _ = client
    session = signup_and_verify(c)
    assert session["user"]["is_verified"] is True
    response = c.get("/v1/auth/me", headers={"Authorization":"Bearer "+session["access_token"]})
    assert response.status_code == 200
    assert response.json()["user"]["contact"] == "test@example.com"


def test_duplicate_signup_rejected(client):
    c, _ = client
    signup_and_verify(c)
    response = c.post("/v1/auth/signup", json={
        "phone_or_email":"test@example.com","password":"StrongPass123"
    })
    assert response.status_code == 409


def test_password_policy(client):
    c, _ = client
    response = c.post("/v1/auth/signup", json={
        "phone_or_email":"a@example.com","password":"alllettersnotdigits"
    })
    assert response.status_code == 422


def test_invalid_verification_code_and_attempt_limit(client):
    c, _ = client
    data = c.post("/v1/auth/signup", json={
        "phone_or_email":"a@example.com","password":"StrongPass123"
    }).json()
    for _ in range(5):
        result = c.post("/v1/auth/verify", json={"challenge_id":data["challenge_id"],"code":"111111"})
        assert result.status_code == 400
    result = c.post("/v1/auth/verify", json={"challenge_id":data["challenge_id"],"code":data["development_verification_code"]})
    assert result.status_code == 429


def test_login_requires_verified_contact(client):
    c, _ = client
    c.post("/v1/auth/signup", json={"phone_or_email":"a@example.com","password":"StrongPass123"})
    response = c.post("/v1/auth/login", json={"phone_or_email":"a@example.com","password":"StrongPass123"})
    assert response.status_code == 403


def test_login_and_bad_password(client):
    c, _ = client
    signup_and_verify(c)
    bad = c.post("/v1/auth/login", json={"phone_or_email":"test@example.com","password":"wrong"})
    assert bad.status_code == 401
    good = c.post("/v1/auth/login", json={"phone_or_email":"test@example.com","password":"StrongPass123"})
    assert good.status_code == 200


def test_refresh_rotation_and_reuse_rejected(client):
    c, _ = client
    session = signup_and_verify(c)
    old = session["refresh_token"]
    refreshed = c.post("/v1/auth/refresh", json={"refresh_token":old})
    assert refreshed.status_code == 200
    new = refreshed.json()["refresh_token"]
    assert new != old
    replay = c.post("/v1/auth/refresh", json={"refresh_token":old})
    assert replay.status_code == 401
    assert c.post("/v1/auth/refresh", json={"refresh_token":new}).status_code == 200


def test_logout_revokes_refresh_token(client):
    c, _ = client
    session = signup_and_verify(c)
    assert c.post("/v1/auth/logout", json={"refresh_token":session["refresh_token"]}).status_code == 204
    assert c.post("/v1/auth/refresh", json={"refresh_token":session["refresh_token"]}).status_code == 401


def test_unauthenticated_and_non_admin_forbidden(client):
    c, _ = client
    assert c.get("/v1/users").status_code == 401
    session = signup_and_verify(c)
    headers={"Authorization":"Bearer "+session["access_token"]}
    assert c.get("/v1/users",headers=headers).status_code == 403


def test_admin_role_management(client):
    c, identity = client
    session = signup_and_verify(c)
    user_id=session["user"]["id"]
    with identity.db() as conn:
        admin_id="admin-test"
        conn.execute("INSERT INTO users(id,contact_type,contact,password_hash,is_verified,is_active,created_at,updated_at) VALUES(?,?,?,?,1,1,1,1)",
                     (admin_id,"email","admin@example.com",identity.password_hash.hash("AdminPassword123")))
        role_id=conn.execute("SELECT id FROM roles WHERE name='admin'").fetchone()["id"]
        conn.execute("INSERT INTO user_roles(user_id,role_id) VALUES(?,?)",(admin_id,role_id))
        admin=conn.execute("SELECT * FROM users WHERE id=?",(admin_id,)).fetchone()
        token=identity.issue_access_token(admin,["admin","user"])
    headers={"Authorization":"Bearer "+token}
    assert c.get("/v1/users",headers=headers).status_code == 200
    assigned=c.put(f"/v1/users/{user_id}/role",headers=headers,json={"role":"admin"})
    assert assigned.status_code == 200
    assert c.get("/v1/users",headers={"Authorization":"Bearer "+session["access_token"]}).status_code == 200


def test_persian_mobile_normalization(client):
    _, identity = client
    kind, normalized=identity.normalize_contact("۰۹۱۲۱۲۳۴۵۶۷")
    assert kind=="phone"
    assert normalized=="09121234567"

def test_login_failure_throttle_persists(client):
    c, identity = client
    signup_and_verify(c, "locked@example.com")
    for _ in range(identity.MAX_LOGIN_FAILURES):
        response = c.post("/v1/auth/login", json={
            "phone_or_email":"locked@example.com", "password":"wrong-password"
        })
        assert response.status_code == 401
    limited = c.post("/v1/auth/login", json={
        "phone_or_email":"locked@example.com", "password":"StrongPass123"
    })
    assert limited.status_code == 429


def test_refresh_token_is_opaque_and_not_stored_in_plaintext(client):
    c, identity = client
    session = signup_and_verify(c)
    raw = session["refresh_token"]
    with identity.db() as conn:
        row = conn.execute("SELECT token_hash FROM refresh_tokens").fetchone()
    assert row["token_hash"] != raw
    assert len(row["token_hash"]) == 64
