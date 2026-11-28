"""Real PostgreSQL adapter integration tests. Run with IDENTITY_DATABASE_URL set."""
import hashlib
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient


@pytest.mark.skipif(not os.getenv("IDENTITY_DATABASE_URL"), reason="PostgreSQL DSN is not configured")
def test_postgresql_signup_verification_login_refresh_and_password_reset(tmp_path):
    import app as identity

    with TestClient(identity.app) as client:
        connection = identity.connect()
        try:
            assert connection.is_postgres is True
            connection.execute("SELECT 1")
        finally:
            connection.close()

        # Verify that accounts from the previous SQLite-backed release can be preserved.
        from migrate_sqlite_to_postgres import migrate_sqlite_to_postgres

        postgres_dsn = identity.IDENTITY_DATABASE_URL
        previous_database_path = identity.DATABASE_PATH
        legacy_database_path = tmp_path / "legacy-identity.sqlite3"
        identity.IDENTITY_DATABASE_URL = ""
        identity.DATABASE_PATH = str(legacy_database_path)
        try:
            identity.init_db()
            legacy_user_id = "legacy-" + uuid.uuid4().hex
            legacy_contact = "legacy-user@example.com"
            now = int(time.time())
            with identity.db() as legacy:
                legacy.execute(
                    """INSERT INTO users(
                           id,contact_type,contact,password_hash,is_verified,is_active,created_at,updated_at
                       ) VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        legacy_user_id,
                        "email",
                        legacy_contact,
                        identity.password_hash.hash("LegacyPass123"),
                        1,
                        1,
                        now,
                        now,
                    ),
                )
                legacy_role = legacy.execute(
                    "SELECT id FROM roles WHERE name='user'"
                ).fetchone()
                legacy.execute(
                    "INSERT INTO user_roles(user_id,role_id) VALUES(?,?)",
                    (legacy_user_id, legacy_role["id"]),
                )
                legacy.execute(
                    "INSERT INTO login_attempts(contact,attempted_at,succeeded) VALUES(?,?,?)",
                    (legacy_contact, now, 1),
                )
        finally:
            identity.IDENTITY_DATABASE_URL = postgres_dsn
            identity.DATABASE_PATH = previous_database_path

        migration = migrate_sqlite_to_postgres(legacy_database_path, postgres_dsn)
        assert migration["status"] == "migrated"
        assert migration["counts"]["users"] == 1
        assert migration["counts"]["user_roles"] == 1
        with identity.db() as migrated:
            legacy = migrated.execute(
                "SELECT id,contact,is_verified FROM users WHERE id=?",
                (legacy_user_id,),
            ).fetchone()
            assert legacy["contact"] == legacy_contact
            assert legacy["is_verified"] == 1
            assert identity.roles_for(migrated, legacy_user_id) == ["user"]
            assert migrated.execute(
                "SELECT COUNT(*) AS n FROM login_attempts WHERE contact=?",
                (legacy_contact,),
            ).fetchone()["n"] == 1

        # Migrate an old SQLite profile and its dependent auth records first.
        from migrate_sqlite_to_postgres import migrate_sqlite_to_postgres

        postgres_dsn = identity.IDENTITY_DATABASE_URL
        original_database_path = identity.DATABASE_PATH
        legacy_database_path = tmp_path / "legacy-identity.sqlite3"
        identity.IDENTITY_DATABASE_URL = ""
        identity.DATABASE_PATH = str(legacy_database_path)
        legacy_user_id = "legacy-" + uuid.uuid4().hex
        legacy_contact = "legacy-user@example.com"
        now = int(time.time())
        try:
            identity.init_db()
            with identity.db() as legacy:
                legacy.execute(
                    """INSERT INTO users(
                           id,contact_type,contact,password_hash,is_verified,is_active,created_at,updated_at
                       ) VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        legacy_user_id, "email", legacy_contact,
                        identity.password_hash.hash("LegacyPass123"), 1, 1, now, now,
                    ),
                )
                legacy_role = legacy.execute(
                    "SELECT id FROM roles WHERE name='user'"
                ).fetchone()
                legacy.execute(
                    "INSERT INTO user_roles(user_id,role_id) VALUES(?,?)",
                    (legacy_user_id, legacy_role["id"]),
                )
                legacy.execute(
                    """INSERT INTO verification_challenges(
                           id,user_id,code_hash,expires_at,created_at
                       ) VALUES(?,?,?,?,?)""",
                    ("legacy-verification", legacy_user_id, "legacy-code-hash", now + 600, now),
                )
                legacy.execute(
                    """INSERT INTO refresh_tokens(
                           id,user_id,token_hash,expires_at,created_at
                       ) VALUES(?,?,?,?,?)""",
                    (
                        "legacy-refresh", legacy_user_id,
                        hashlib.sha256(b"legacy-refresh-token").hexdigest(), now + 86400, now,
                    ),
                )
                legacy.execute(
                    "INSERT INTO login_attempts(contact,attempted_at,succeeded) VALUES(?,?,?)",
                    (legacy_contact, now, 1),
                )
                legacy.execute(
                    """INSERT INTO password_reset_challenges(
                           id,user_id,code_hash,expires_at,created_at
                       ) VALUES(?,?,?,?,?)""",
                    ("legacy-reset", legacy_user_id, "legacy-reset-hash", now + 600, now),
                )
        finally:
            identity.IDENTITY_DATABASE_URL = postgres_dsn
            identity.DATABASE_PATH = original_database_path

        migration = migrate_sqlite_to_postgres(legacy_database_path, postgres_dsn)
        assert migration["status"] == "migrated"
        assert migration["counts"]["users"] == 1
        assert migration["counts"]["user_roles"] == 1
        assert migration["counts"]["verification_challenges"] == 1
        assert migration["counts"]["refresh_tokens"] == 1
        assert migration["counts"]["login_attempts"] == 1
        assert migration["counts"]["password_reset_challenges"] == 1
        with identity.db() as migrated:
            legacy = migrated.execute(
                "SELECT id,contact,is_verified FROM users WHERE id=?",
                (legacy_user_id,),
            ).fetchone()
            assert legacy["contact"] == legacy_contact
            assert legacy["is_verified"] == 1
            assert identity.roles_for(migrated, legacy_user_id) == ["user"]
            assert migrated.execute(
                "SELECT COUNT(*) AS n FROM refresh_tokens WHERE id='legacy-refresh'"
            ).fetchone()["n"] == 1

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
