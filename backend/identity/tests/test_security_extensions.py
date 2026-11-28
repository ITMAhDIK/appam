import app as identity
import time
import security_routes
import otp_delivery
import pytest
from fastapi.testclient import TestClient

@pytest.fixture()
def recovery_client(tmp_path, monkeypatch):
    path=str(tmp_path/"identity-recovery.sqlite3")
    monkeypatch.delenv("IDENTITY_DATABASE_URL",raising=False)
    monkeypatch.setenv("APP_ENV","test")
    monkeypatch.setenv("IDENTITY_DATABASE_PATH",path)
    identity.IDENTITY_DATABASE_URL=""
    identity.DATABASE_PATH=path
    security_routes.DB_PATH=path
    identity.init_db()
    with TestClient(identity.app) as client:
        yield client

def verified_user(client):
    signup=client.post("/v1/auth/signup",json={
        "phone_or_email":"recovery@example.com","password":"StrongPass123"})
    assert signup.status_code==201
    data=signup.json()
    verified=client.post("/v1/auth/verify",json={
        "challenge_id":data["challenge_id"],
        "code":data["development_verification_code"]})
    assert verified.status_code==200
    return verified.json()

def test_password_reset_changes_password_and_revokes_refresh(recovery_client,monkeypatch):
    monkeypatch.setattr(otp_delivery,"deliver_otp",lambda **kwargs:None)
    session=verified_user(recovery_client)
    response=recovery_client.post("/v1/auth/password-reset/request",json={
        "phone_or_email":"recovery@example.com"})
    assert response.status_code==202
    data=response.json()
    reset=recovery_client.post("/v1/auth/password-reset/confirm",json={
        "challenge_id":data["challenge_id"],
        "code":data["development_verification_code"],
        "new_password":"Replacement456"})
    assert reset.status_code==200
    assert reset.json()["sessions_revoked"] is True
    assert recovery_client.post("/v1/auth/refresh",json={
        "refresh_token":session["refresh_token"]}).status_code==401
    assert recovery_client.post("/v1/auth/login",json={
        "phone_or_email":"recovery@example.com","password":"Replacement456"}).status_code==200

def test_password_reset_does_not_reveal_unknown_accounts(recovery_client):
    response=recovery_client.post("/v1/auth/password-reset/request",json={
        "phone_or_email":"unknown@example.com"})
    assert response.status_code==202
    assert response.json()["accepted"] is True
    assert response.json()["challenge_id"]
    assert response.json()["expires_in"] > 0

def test_password_reset_wrong_code_is_rejected(recovery_client,monkeypatch):
    monkeypatch.setattr(otp_delivery,"deliver_otp",lambda **kwargs:None)
    verified_user(recovery_client)
    data=recovery_client.post("/v1/auth/password-reset/request",json={
        "phone_or_email":"recovery@example.com"}).json()
    response=recovery_client.post("/v1/auth/password-reset/confirm",json={
        "challenge_id":data["challenge_id"],"code":"123456",
        "new_password":"Replacement456"})
    assert response.status_code==400

def test_verification_resend_rotates_challenge_and_applies_cooldown(recovery_client,monkeypatch):
    monkeypatch.setattr(otp_delivery,"deliver_otp",lambda **kwargs:None)
    monkeypatch.setattr(security_routes,"COOLDOWN",0)
    signup=recovery_client.post("/v1/auth/signup",json={
        "phone_or_email":"recovery@example.com","password":"StrongPass123"}).json()
    resend=recovery_client.post("/v1/auth/verification/resend",json={
        "challenge_id":signup["challenge_id"]})
    assert resend.status_code==202
    data=resend.json()
    assert data["challenge_id"]!=signup["challenge_id"]
    monkeypatch.setattr(security_routes,"COOLDOWN",60)
    assert recovery_client.post("/v1/auth/verification/resend",json={"challenge_id":signup["challenge_id"]}).status_code==429
    assert recovery_client.post("/v1/auth/verify",json={
        "challenge_id":data["challenge_id"],
        "code":data["development_verification_code"]}).status_code==200
    assert recovery_client.post("/v1/auth/verification/resend",json={
        "challenge_id":signup["challenge_id"]}).status_code==404

def test_signup_delivery_failure_returns_retryable_challenge(recovery_client,monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("provider unavailable")
    monkeypatch.setattr(otp_delivery,"deliver_otp",fail)
    response=recovery_client.post("/v1/auth/signup",json={
        "phone_or_email":"retry@example.com","password":"StrongPass123"})
    assert response.status_code==503
    assert response.json()["detail"]["challenge_id"]

def _age_verification_challenge(challenge_id):
    with identity.db() as conn:
        conn.execute(
            "UPDATE verification_challenges SET created_at=? WHERE id=?",
            (int(time.time()) - security_routes.COOLDOWN - 5, challenge_id),
        )


def test_successful_resend_invalidates_previous_code(recovery_client, monkeypatch):
    monkeypatch.setattr(security_routes, "deliver_otp", lambda **kwargs: None)
    signup = recovery_client.post("/v1/auth/signup", json={
        "phone_or_email": "resend-success@example.com",
        "password": "StrongPass123",
    })
    assert signup.status_code == 201
    old = signup.json()
    _age_verification_challenge(old["challenge_id"])

    resent = recovery_client.post("/v1/auth/verification/resend", json={
        "challenge_id": old["challenge_id"],
    })
    assert resent.status_code == 202
    replacement = resent.json()
    assert replacement["challenge_id"] != old["challenge_id"]

    old_code = recovery_client.post("/v1/auth/verify", json={
        "challenge_id": old["challenge_id"],
        "code": old["development_verification_code"],
    })
    assert old_code.status_code == 400

    new_code = recovery_client.post("/v1/auth/verify", json={
        "challenge_id": replacement["challenge_id"],
        "code": replacement["development_verification_code"],
    })
    assert new_code.status_code == 200


def test_failed_resend_preserves_previous_usable_challenge(recovery_client, monkeypatch):
    def fail_delivery(**kwargs):
        raise RuntimeError("temporary provider outage")

    monkeypatch.setattr(security_routes, "deliver_otp", fail_delivery)
    signup = recovery_client.post("/v1/auth/signup", json={
        "phone_or_email": "resend-failure@example.com",
        "password": "StrongPass123",
    })
    assert signup.status_code == 201
    old = signup.json()
    _age_verification_challenge(old["challenge_id"])

    resent = recovery_client.post("/v1/auth/verification/resend", json={
        "challenge_id": old["challenge_id"],
    })
    assert resent.status_code == 503
    assert resent.json()["detail"]["challenge_id"] == old["challenge_id"]

    verification = recovery_client.post("/v1/auth/verify", json={
        "challenge_id": old["challenge_id"],
        "code": old["development_verification_code"],
    })
    assert verification.status_code == 200


def test_password_reset_rejects_weak_password_at_api_boundary(recovery_client):
    response = recovery_client.post("/v1/auth/password-reset/confirm", json={
        "challenge_id": "not-a-real-challenge",
        "code": "123456",
        "new_password": "1234567890",
    })
    assert response.status_code == 422

