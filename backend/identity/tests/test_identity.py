import time
import importlib
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "identity-test.sqlite3"
    monkeypatch.delenv("IDENTITY_DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("IDENTITY_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("IDENTITY_JWT_SECRET", "test-secret-with-at-least-32-characters-long")
    import app as identity
    identity.IDENTITY_DATABASE_URL = ""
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


def test_verification_accepts_persian_and_arabic_digits(client):
    c, _ = client
    signup = c.post("/v1/auth/signup", json={
        "phone_or_email": "persian-otp@example.com",
        "password": "StrongPass123",
    })
    assert signup.status_code == 201
    code = signup.json()["development_verification_code"]
    persian_code = code.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    response = c.post("/v1/auth/verify", json={
        "challenge_id": signup.json()["challenge_id"],
        "code": persian_code,
    })
    assert response.status_code == 200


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
    as_admin=c.get("/v1/users",headers={"Authorization":"Bearer "+session["access_token"]})
    assert as_admin.status_code == 200
    current=next(item for item in as_admin.json()["items"] if item["id"]==user_id)
    assert "admin" in current["roles"]
    assert c.delete(f"/v1/users/{user_id}/role/admin",headers=headers).status_code == 200
    demoted=c.get("/v1/users",headers={"Authorization":"Bearer "+session["access_token"]})
    assert demoted.status_code == 403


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


def make_admin(identity):
    with identity.db() as conn:
        admin_id = "admin-" + str(__import__("uuid").uuid4())
        conn.execute(
            "INSERT INTO users(id,contact_type,contact,password_hash,is_verified,is_active,created_at,updated_at) VALUES(?,?,?,?,1,1,1,1)",
            (admin_id, "email", admin_id + "@example.com",
             identity.password_hash.hash("AdminPassword123")),
        )
        role_id = conn.execute("SELECT id FROM roles WHERE name='admin'").fetchone()["id"]
        conn.execute("INSERT INTO user_roles(user_id,role_id) VALUES(?,?)", (admin_id, role_id))
        user = conn.execute("SELECT * FROM users WHERE id=?", (admin_id,)).fetchone()
        token = identity.issue_access_token(user, ["admin", "user"])
    return admin_id, {"Authorization": "Bearer " + token}


def test_verification_code_is_single_use_and_expires(client, monkeypatch):
    c, identity = client
    challenge_once = c.post("/v1/auth/signup", json={
        "phone_or_email": "once@example.com", "password": "StrongPass123"
    }).json()
    verify_payload = {
        "challenge_id": challenge_once["challenge_id"],
        "code": challenge_once["development_verification_code"],
    }
    assert c.post("/v1/auth/verify", json=verify_payload).status_code == 200
    assert c.post("/v1/auth/verify", json=verify_payload).status_code == 400

    challenge_expired = c.post("/v1/auth/signup", json={
        "phone_or_email": "expired@example.com", "password": "StrongPass123"
    }).json()
    monkeypatch.setattr(identity, "now_ts", lambda: int(time.time()) + identity.OTP_TTL_SECONDS + 5)
    expired = c.post("/v1/auth/verify", json={
        "challenge_id": challenge_expired["challenge_id"],
        "code": challenge_expired["development_verification_code"],
    })
    assert expired.status_code == 400


def test_access_token_rejects_expired_and_missing_subject(client):
    import time
    import jwt
    c, identity = client
    expired = jwt.encode({
        "sub": "nobody", "iss": "appam-identity", "iat": int(time.time()) - 100,
        "exp": int(time.time()) - 1, "type": "access",
    }, identity.JWT_SECRET, algorithm="HS256")
    missing_sub = jwt.encode({
        "iss": "appam-identity", "iat": int(time.time()),
        "exp": int(time.time()) + 300, "type": "access",
    }, identity.JWT_SECRET, algorithm="HS256")
    assert c.get("/v1/auth/me", headers={"Authorization": "Bearer " + expired}).status_code == 401
    assert c.get("/v1/auth/me", headers={"Authorization": "Bearer " + missing_sub}).status_code == 401


def test_deactivated_account_cannot_use_existing_access_or_login(client):
    c, identity = client
    session = signup_and_verify(c, "inactive@example.com")
    with identity.db() as conn:
        conn.execute("UPDATE users SET is_active=0 WHERE id=?", (session["user"]["id"],))
    headers = {"Authorization": "Bearer " + session["access_token"]}
    assert c.get("/v1/auth/me", headers=headers).status_code == 401
    assert c.post("/v1/auth/login", json={
        "phone_or_email": "inactive@example.com", "password": "StrongPass123"
    }).status_code == 401
    assert c.post("/v1/auth/refresh", json={
        "refresh_token": session["refresh_token"]
    }).status_code == 401


def test_admin_can_deactivate_and_reactivate_user_but_not_self(client):
    c, identity = client
    session = signup_and_verify(c, "managed@example.com")
    user_id = session["user"]["id"]
    admin_id, admin_headers = make_admin(identity)
    assert c.patch(f"/v1/users/{user_id}/status", headers=admin_headers,
                   json={"is_active": False}).json()["is_active"] is False
    assert c.get("/v1/auth/me", headers={
        "Authorization": "Bearer " + session["access_token"]
    }).status_code == 401
    assert c.patch(f"/v1/users/{user_id}/status", headers=admin_headers,
                   json={"is_active": True}).status_code == 200
    assert c.patch(f"/v1/users/{admin_id}/status", headers=admin_headers,
                   json={"is_active": False}).status_code == 400
    assert c.patch(f"/v1/users/unknown/status", headers=admin_headers,
                   json={"is_active": False}).status_code == 404


def test_last_admin_cannot_be_removed_and_unknown_role_is_rejected(client):
    c, identity = client
    admin_id, headers = make_admin(identity)
    assert c.delete(f"/v1/users/{admin_id}/role/admin", headers=headers).status_code == 400
    with identity.db() as conn:
        second_id = "second-admin"
        conn.execute(
            "INSERT INTO users(id,contact_type,contact,password_hash,is_verified,is_active,created_at,updated_at) VALUES(?,?,?,?,1,1,1,1)",
            (second_id, "email", "second-admin@example.com",
             identity.password_hash.hash("AdminPassword123")),
        )
        role_id = conn.execute("SELECT id FROM roles WHERE name='admin'").fetchone()["id"]
        conn.execute("INSERT INTO user_roles(user_id,role_id) VALUES(?,?)", (second_id, role_id))
    assert c.delete(f"/v1/users/{second_id}/role/admin", headers=headers).status_code == 200
    assert c.delete(f"/v1/users/{second_id}/role/owner", headers=headers).status_code == 422
    assert c.delete("/v1/users/missing/role/user", headers=headers).status_code == 404


def test_signup_normalizes_email_and_rejects_invalid_contacts(client):
    c, identity = client
    result = c.post("/v1/auth/signup", json={
        "phone_or_email": "  Person@Example.COM  ", "password": "StrongPass123"
    })
    assert result.status_code == 201
    assert result.json()["contact"] == "person@example.com"
    assert c.post("/v1/auth/signup", json={
        "phone_or_email": "not-an-email", "password": "StrongPass123"
    }).status_code == 422
    assert identity.normalize_contact("+989121234567") == ("phone", "09121234567")


def test_production_signup_never_returns_development_otp(client, monkeypatch):
    c, identity = client
    monkeypatch.setattr(identity, "APP_ENV", "production")
    result = c.post("/v1/auth/signup", json={
        "phone_or_email": "production@example.com", "password": "StrongPass123"
    })
    assert result.status_code == 201
    assert "development_verification_code" not in result.json()
