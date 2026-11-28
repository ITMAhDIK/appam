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
    result = runtime.runtime_capabilities()
    assert result["status"] == "unavailable"
    assert result["kvm"] is False
    assert result["android_emulator"] is False
    assert result["apk_execution"] is False
    assert result["screen_stream"] is False
    assert result["touch_input"] is False
    assert result["boot_timeout_seconds"] == runtime.BOOT_TIMEOUT_SECONDS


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


def test_runtime_session_rejected_until_real_kvm_available_and_arbitrary_apk_is_not_accepted(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM unavailable."))
    response = c.post(
        "/v1/runtime/sessions",
        headers=auth(),
        json={"project_id": "project-1", "build_id": "build-1"},
    )
    assert response.status_code == 503
    assert "KVM unavailable" in response.text

    arbitrary_upload = c.post(
        "/v1/runtime/sessions",
        headers={**auth(), "Content-Type": "application/vnd.android.package-archive"},
        content=b"not-an-apk",
    )
    assert arbitrary_upload.status_code == 422
    c.close()


def test_runtime_downloads_only_owner_verified_build_artifacts_and_checks_sha(tmp_path, monkeypatch):
    import asyncio
    import hashlib
    import json

    payload = b"test-apk-artifact-bytes"
    sha256 = hashlib.sha256(payload).hexdigest()
    calls = []

    class FakeResponse:
        def __init__(self, status_code, body=None, headers=None):
            self.status_code = status_code
            self.body = body
            self.headers = headers or {}

        def json(self):
            return self.body

        async def aiter_bytes(self):
            yield payload

    class FakeStream:
        async def __aenter__(self):
            return FakeResponse(200, headers={"content-length": str(len(payload))})

        async def __aexit__(self, *args):
            return None

    class FakeClient:
        def __init__(self, *args, **kwargs):
            calls.append(("client", kwargs))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, path, headers):
            calls.append(("metadata", path, headers))
            return FakeResponse(200, body={"build": {
                "id": "build-1",
                "project_id": "project-1",
                "project_version_id": "version-1",
                "status": "succeeded",
                "artifact": {"sha256": sha256, "size_bytes": len(payload)},
            }})

        def stream(self, method, path, headers):
            calls.append(("artifact", method, path, headers))
            return FakeStream()

    monkeypatch.setattr(runtime.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(runtime, "BUILD_URL", "http://build.test:8005")
    target = tmp_path / "session" / "app.apk"
    target.parent.mkdir(parents=True)

    expected, actual, version, size = asyncio.run(
        runtime.fetch_verified_build_artifact(
            "project-1", "build-1", "Bearer owner-access-token", target
        )
    )

    assert expected == actual == sha256
    assert version == "version-1"
    assert size == len(payload)
    assert target.read_bytes() == payload
    assert calls[1][2]["Authorization"] == "Bearer owner-access-token"
    assert calls[2][3]["Authorization"] == "Bearer owner-access-token"


def test_runtime_rejects_builds_that_do_not_belong_to_the_requested_project(tmp_path, monkeypatch):
    import asyncio
    from fastapi import HTTPException

    class FakeResponse:
        status_code = 200
        headers = {}

        def json(self):
            return {"build": {
                "id": "build-1",
                "project_id": "another-project",
                "status": "succeeded",
                "artifact": {"sha256": "0" * 64, "size_bytes": 4},
            }}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(runtime.httpx, "AsyncClient", FakeClient)
    target = tmp_path / "session" / "app.apk"
    target.parent.mkdir(parents=True)

    try:
        asyncio.run(runtime.fetch_verified_build_artifact(
            "project-1", "build-1", "Bearer owner-token", target
        ))
    except HTTPException as error:
        assert error.status_code == 404
    else:
        raise AssertionError("A Build from another project was accepted.")
    assert not target.exists()


def test_runtime_websocket_authenticates_before_streaming_frames_and_forwards_touch(tmp_path, monkeypatch):
    from types import SimpleNamespace

    c = client(tmp_path, monkeypatch)
    now = int(time.time())
    with runtime.db() as conn:
        conn.execute(
            """INSERT INTO runtime_sessions
            (id,owner_id,project_id,build_id,state,avd_name,emulator_port,package_name,
             activity_name,apk_sha256,apk_size,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ws-session", "owner-1", "project-1", "build-1", "running", "avd-ws",
             5554, "com.appam.test", "com.appam.test.MainActivity", "1" * 64, 12, now, now),
        )

    monkeypatch.setitem(runtime.processes, "ws-session", {
        "process": SimpleNamespace(returncode=None),
        "serial": "emulator-5554",
        "stream_clients": 0,
        "last_activity": time.monotonic(),
        "log_handle": None,
    })

    async def fake_capture(_serial):
        return b"\xff\xd8test-jpeg-frame"

    async def fake_touch(_serial, message):
        return {"type": "input_ack", "action": message["type"]}

    monkeypatch.setattr(runtime, "capture_jpeg", fake_capture)
    monkeypatch.setattr(runtime, "touch_input", fake_touch)

    with c.websocket_connect("/v1/runtime/sessions/ws-session/stream") as socket:
        socket.send_json({"type": "auth", "token": auth()["Authorization"].split(" ", 1)[1]})
        assert socket.receive_json()["type"] == "auth_ack"
        assert socket.receive_bytes().startswith(b"\xff\xd8")
        socket.send_json({"type": "tap", "x": 0.5, "y": 0.5})
        acknowledged = False
        for _ in range(20):
            item = socket.receive()
            if item.get("text"):
                payload = __import__("json").loads(item["text"])
                if payload.get("type") == "input_ack":
                    acknowledged = payload.get("action") == "tap"
                    break
        assert acknowledged
    c.close()


def test_development_software_acceleration_is_opt_in_and_reports_real_emulator_capabilities(monkeypatch):
    monkeypatch.setattr(runtime, "APP_ENV", "development")
    monkeypatch.setattr(runtime, "ACCELERATOR_MODE", "software")
    monkeypatch.setattr(runtime, "ALLOW_SOFTWARE_ACCELERATION", True)
    monkeypatch.setattr(runtime, "android_sdk_preflight", lambda: (True, "Android SDK ready."))
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM is not mounted."))
    capabilities = runtime.runtime_capabilities()
    assert capabilities["status"] == "ready"
    assert capabilities["kvm"] is False
    assert capabilities["hardware_acceleration"] is False
    assert capabilities["acceleration_mode"] == "software"
    assert capabilities["android_emulator"] is True
    assert capabilities["apk_execution"] is True
    assert capabilities["screen_stream"] is True
    assert capabilities["touch_input"] is True


def test_software_acceleration_is_never_allowed_in_production(monkeypatch):
    monkeypatch.setattr(runtime, "APP_ENV", "production")
    monkeypatch.setattr(runtime, "ACCELERATOR_MODE", "software")
    monkeypatch.setattr(runtime, "ALLOW_SOFTWARE_ACCELERATION", True)
    monkeypatch.setattr(runtime, "android_sdk_preflight", lambda: (True, "Android SDK ready."))
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM is not mounted."))
    capabilities = runtime.runtime_capabilities()
    assert capabilities["status"] == "unavailable"
    assert capabilities["acceleration_mode"] is None
    assert capabilities["android_emulator"] is False


def test_software_acceleration_remains_disabled_without_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(runtime, "APP_ENV", "development")
    monkeypatch.setattr(runtime, "ACCELERATOR_MODE", "software")
    monkeypatch.setattr(runtime, "ALLOW_SOFTWARE_ACCELERATION", False)
    monkeypatch.setattr(runtime, "android_sdk_preflight", lambda: (True, "Android SDK ready."))
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM is not mounted."))
    capabilities = runtime.runtime_capabilities()
    assert capabilities["status"] == "unavailable"
    assert capabilities["android_emulator"] is False

def test_emulator_environment_enables_tcg_only_for_software_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "AVD_HOME", tmp_path / "avd")
    monkeypatch.setenv("ANDROID_I_WANT_MY_TCG", "stale-host-value")

    software_env = runtime.emulator_environment("software")
    assert software_env["ANDROID_AVD_HOME"] == str(tmp_path / "avd")
    assert software_env["ANDROID_I_WANT_MY_TCG"] == "yes"

    kvm_env = runtime.emulator_environment("kvm")
    assert "ANDROID_I_WANT_MY_TCG" not in kvm_env
    assert runtime.os.environ["ANDROID_I_WANT_MY_TCG"] == "stale-host-value"


def test_emulator_environment_rejects_unknown_acceleration_mode():
    try:
        runtime.emulator_environment("tcg-ish")
    except ValueError as error:
        assert "Unsupported" in str(error)
    else:
        raise AssertionError("An unknown Android Emulator acceleration mode was accepted.")


def test_development_software_mode_health_is_ready_without_claiming_hardware_kvm(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, "APP_ENV", "development")
    monkeypatch.setattr(runtime, "ACCELERATOR_MODE", "software")
    monkeypatch.setattr(runtime, "ALLOW_SOFTWARE_ACCELERATION", True)
    monkeypatch.setattr(runtime, "android_sdk_preflight", lambda: (True, "Android SDK ready."))
    monkeypatch.setattr(runtime, "detect_kvm", lambda: (False, "KVM is not mounted."))

    response = c.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["kvm"] is False
    assert body["hardware_acceleration"] is False
    assert body["acceleration_mode"] == "software"
    assert body["android_emulator"] is True
    c.close()
