import time

import jwt
from fastapi.testclient import TestClient
import app as runtime

SECRET = "runtime-engine-tests-secret-with-more-than-32-characters"


def auth(user_id="owner-1"):
    token = jwt.encode(
        {"sub": user_id, "iss": "appam-identity", "iat": 1700000000,
         "exp": 1900000000, "type": "access", "roles": ["user"]},
        SECRET, algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def client(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "DATABASE_PATH", str(tmp_path / "runtime.sqlite3"))
    monkeypatch.setattr(runtime, "JWT_SECRET", SECRET)
    monkeypatch.setattr(runtime, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(runtime, "SESSION_ROOT", tmp_path / "sessions")
    monkeypatch.setattr(runtime, "AVD_HOME", tmp_path / "avd")
    runtime.init_db()
    return TestClient(runtime.app)


def test_runtime_capabilities_never_claim_kvm_when_device_is_missing(monkeypatch):
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM device is missing."))
    with TestClient(runtime.app) as c:
        result = c.get("/v1/runtime/capabilities")
    assert result.status_code == 200
    assert result.json()["status"] == "unavailable"
    assert result.json()["kvm"] is False
    assert result.json()["android_emulator"] is False
    assert result.json()["apk_execution"] is False
    assert result.json()["screen_stream"] is False
    assert result.json()["touch_input"] is False


def test_runtime_session_endpoints_require_identity_token(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    assert c.get("/v1/runtime/sessions").status_code == 401
    assert c.get("/v1/runtime/sessions/not-a-session").status_code == 401
    c.close()


def test_runtime_sessions_are_owner_scoped(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    now = int(time.time())
    with runtime.db() as conn:
        conn.execute(
            """INSERT INTO runtime_sessions
            (id,owner_id,project_id,build_id,state,avd_name,emulator_port,package_name,
             activity_name,apk_sha256,apk_size,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("session-1", "owner-1", "project-1", "build-1", "running", "avd1",
             5554, "com.appam.test", "com.appam.test.MainActivity", "0" * 64, 12, now, now),
        )
    assert c.get("/v1/runtime/sessions/session-1", headers=auth("other-user")).status_code == 404
    assert c.get("/v1/runtime/sessions/session-1", headers=auth()).status_code == 200
    c.close()


def test_touch_coordinates_are_normalized_and_bounded():
    assert runtime.normalized_coordinate(0, 1080) == 0
    assert runtime.normalized_coordinate(1, 1080) == 1079
    assert runtime.normalized_coordinate(0.5, 1920) == 960
    for invalid in (-0.1, 1.1, "0.5", True, None):
        try:
            runtime.normalized_coordinate(invalid, 100)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Invalid touch coordinate was accepted: {invalid!r}")


def test_apk_upload_is_rejected_until_real_kvm_is_available(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM unavailable."))
    response = c.post(
        "/v1/runtime/sessions", headers={
            **auth(), "Content-Type": "application/vnd.android.package-archive",
            "X-Appam-Project-Id": "project-1", "X-Appam-Build-Id": "build-1",
        }, content=b"not-an-apk",
    )
    assert response.status_code == 503
    assert "KVM unavailable" in response.text
    c.close()
