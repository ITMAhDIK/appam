import time
import uuid
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

import app as build_app
from kube_executor import KubernetesBuildExecutor


SECRET = "android-build-tests-secret-with-at-least-32-chars"


def token(user_id="owner-1"):
    raw = jwt.encode({
        "sub": user_id,
        "iss": "appam-identity",
        "iat": int(time.time()),
        "exp": int(time.time()) + 600,
        "type": "access",
        "roles": ["user"],
    }, SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {raw}"}


def snapshot():
    return {
        "settings.gradle.kts": {"content": 'rootProject.name = "Demo"\n'},
        "build.gradle.kts": {"content": 'plugins { id("com.android.application") version "9.4.0" apply false }\n'},
        "app/build.gradle.kts": {"content": 'plugins { id("com.android.application") }\n'},
        "app/src/main/AndroidManifest.xml": {"content": '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application /></manifest>'},
        "app/src/main/java/MainActivity.kt": {"content": "class MainActivity"},
    }


class ProjectResponse:
    status_code = 200
    def json(self):
        return {"version": {
            "id": "version-1",
            "project_id": "project-1",
            "files": snapshot(),
        }}


class FakeProjectClient:
    def __init__(self, **kwargs):
        pass
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        return None
    async def get(self, path, headers):
        return ProjectResponse()


class FakeExecutor:
    def __init__(self):
        self.state = "succeeded"
        self.submitted = []
        self.cancelled = []
    def is_configured(self):
        return True
    def submit(self, build_id, variant):
        self.submitted.append((build_id, variant))
        output = build_app.DATA_ROOT / build_id / "output"
        output.mkdir(parents=True, exist_ok=True)
        (output / "app-debug.apk").write_bytes(b"PK\\x03\\x04test-apk")
        return f"appam-build-{build_id[:10]}"
    def inspect(self, job_name):
        return {"state": self.state, "reason": "simulated build failure" if self.state == "failed" else ""}
    def logs(self, job_name):
        return "Gradle task assembleDebug completed."
    def cancel(self, job_name):
        self.cancelled.append(job_name)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(build_app, "DATABASE_PATH", str(tmp_path / "builds.sqlite3"))
    monkeypatch.setattr(build_app, "DATA_ROOT", tmp_path / "build-data")
    monkeypatch.setattr(build_app, "JWT_SECRET", SECRET)
    monkeypatch.setattr(build_app.httpx, "AsyncClient", FakeProjectClient)
    fake_executor = FakeExecutor()
    monkeypatch.setattr(build_app, "executor", fake_executor)
    build_app.init_db()
    with TestClient(build_app.app) as test_client:
        yield test_client, fake_executor


def create_build(client, headers=None):
    return client.post("/v1/builds", headers=headers or token(), json={
        "project_id": "project-1",
        "project_version_id": "version-1",
        "variant": "debug",
    })


def test_build_requires_authentication(client):
    c, _ = client
    assert c.post("/v1/builds", json={
        "project_id": "project-1", "project_version_id": "version-1"
    }).status_code == 401


def test_build_submits_job_and_downloads_real_artifact_contract(client):
    c, executor = client
    created = create_build(c)
    assert created.status_code == 202
    build = created.json()
    assert build["status"] == "queued"
    assert executor.submitted[0][1] == "debug"

    status_response = c.get(f"/v1/builds/{build['id']}", headers=token())
    assert status_response.status_code == 200
    result = status_response.json()["build"]
    assert result["status"] == "succeeded"
    assert result["artifact"]["name"] == "app-debug.apk"
    assert len(result["artifact"]["sha256"]) == 64

    download = c.get(f"/v1/builds/{build['id']}/artifact", headers=token())
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/vnd.android.package-archive")
    assert download.content.startswith(b"PK")


def test_build_and_artifact_are_owner_scoped(client):
    c, _ = client
    created = create_build(c).json()
    other = token("another-user")
    assert c.get(f"/v1/builds/{created['id']}", headers=other).status_code == 404
    assert c.get(f"/v1/builds/{created['id']}/artifact", headers=other).status_code == 404
    assert c.get(f"/v1/builds/{created['id']}/logs", headers=other).status_code == 404
    assert c.delete(f"/v1/builds/{created['id']}", headers=other).status_code == 404


def test_build_logs_and_cancel_are_available_to_owner(client):
    c, executor = client
    created = create_build(c).json()
    assert "assembleDebug" in c.get(
        f"/v1/builds/{created['id']}/logs", headers=token()
    ).json()["logs"]
    executor.state = "running"
    # Mark the record as running to exercise the cancel state transition.
    with build_app.db() as conn:
        conn.execute("UPDATE android_builds SET state='running' WHERE id=?", (created["id"],))
    cancelled = c.delete(f"/v1/builds/{created['id']}", headers=token())
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert executor.cancelled


def test_unsafe_snapshot_paths_are_rejected_before_scheduling(client):
    c, executor = client
    bad = snapshot()
    bad["../outside.txt"] = {"content": "not allowed"}
    class BadResponse(ProjectResponse):
        def json(self):
            return {"version": {"id": "version-1", "project_id": "project-1", "files": bad}}
    class BadClient(FakeProjectClient):
        async def get(self, path, headers):
            return BadResponse()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(build_app.httpx, "AsyncClient", BadClient)
    try:
        response = create_build(c)
    finally:
        monkeypatch.undo()
    assert response.status_code == 422
    assert executor.submitted == []


def test_private_signing_material_is_rejected(client):
    c, executor = client
    bad = snapshot()
    bad["release-key.jks"] = {"content": "private signing key"}
    class BadResponse(ProjectResponse):
        def json(self):
            return {"version": {"id": "version-1", "project_id": "project-1", "files": bad}}
    class BadClient(FakeProjectClient):
        async def get(self, path, headers):
            return BadResponse()
    old = build_app.httpx.AsyncClient
    build_app.httpx.AsyncClient = BadClient
    try:
        response = create_build(c)
    finally:
        build_app.httpx.AsyncClient = old
    assert response.status_code == 422
    assert executor.submitted == []


def test_failed_build_reports_failure_and_does_not_offer_artifact(client):
    c, executor = client
    created = create_build(c).json()
    executor.state = "failed"
    result = c.get(f"/v1/builds/{created['id']}", headers=token()).json()["build"]
    assert result["status"] == "failed"
    assert result["artifact"] is None
    assert c.get(f"/v1/builds/{created['id']}/artifact", headers=token()).status_code == 409


def test_only_debug_variant_is_accepted(client):
    c, executor = client
    response = c.post("/v1/builds", headers=token(), json={
        "project_id": "project-1", "project_version_id": "version-1", "variant": "release"
    })
    assert response.status_code == 422
    assert executor.submitted == []


def test_kubernetes_job_has_hard_isolation_and_resource_limits(monkeypatch):
    from kubernetes import client as kube_client

    monkeypatch.setenv("ANDROID_BUILD_PVC_NAME", "build-data")
    monkeypatch.setenv("ANDROID_BUILD_WORKER_IMAGE", "registry.example/appam-builder:test")
    monkeypatch.setenv("ANDROID_BUILD_TIMEOUT_SECONDS", "900")
    monkeypatch.setenv("ANDROID_BUILD_IMAGE_PULL_SECRET", "appam-ghcr-pull")
    class Batch:
        def create_namespaced_job(self, namespace, body):
            self.job = body
    batch = Batch()
    executor = KubernetesBuildExecutor(batch_api=batch, core_api=object())
    build_id = str(uuid.uuid4())
    job_name = executor.submit(build_id, "debug")
    job = batch.job
    pod = job.spec.template.spec
    container = pod.containers[0]
    assert job_name.startswith("appam-build-")
    assert job.spec.backoff_limit == 0
    assert job.spec.active_deadline_seconds == 900
    assert pod.automount_service_account_token is False
    assert pod.host_network is False and pod.host_pid is False and pod.host_ipc is False
    assert [secret.name for secret in pod.image_pull_secrets] == ["appam-ghcr-pull"]
    assert container.security_context.run_as_non_root is True
    assert container.security_context.allow_privilege_escalation is False
    assert container.security_context.read_only_root_filesystem is True
    assert container.security_context.capabilities.drop == ["ALL"]
    assert container.resources.limits["memory"] == "4Gi"
    assert container.volume_mounts[0].sub_path == build_id
    assert container.volume_mounts[0].mount_path == "/workspace"
    assert all(v.host_path is None for v in pod.volumes)


def test_worker_job_omits_pull_secret_for_public_registry(monkeypatch):
    monkeypatch.delenv("ANDROID_BUILD_IMAGE_PULL_SECRET", raising=False)
    from kube_executor import KubernetesBuildExecutor

    class Batch:
        def create_namespaced_job(self, namespace, body):
            self.job = body

    fake = Batch()
    executor = KubernetesBuildExecutor(batch_api=fake, core_api=object())
    executor.submit(str(uuid.uuid4()), "debug")
    assert fake.job.spec.template.spec.image_pull_secrets is None


def test_new_build_refreshes_finished_worker_before_active_quota(client):
    c, executor = client
    first = create_build(c)
    assert first.status_code == 202
    first_id = first.json()["id"]
    # The fake worker has already finished, but the stored record has not yet
    # been polled. Creating the next build reconciles it before counting quota.
    second = create_build(c)
    assert second.status_code == 202
    first_status = c.get(f"/v1/builds/{first_id}", headers=token()).json()["build"]
    assert first_status["status"] == "succeeded"


def test_build_identifier_validation_rejects_path_like_ids(client):
    c, executor = client
    response = c.post("/v1/builds", headers=token(), json={
        "project_id": "../other-project",
        "project_version_id": "version-1",
        "variant": "debug",
    })
    assert response.status_code == 422
    assert executor.submitted == []


def test_executor_readiness_requires_a_bound_readwrite_many_pvc(monkeypatch):
    monkeypatch.setenv("ANDROID_BUILD_PVC_NAME", "appam-android-build-data")
    monkeypatch.setenv("ANDROID_BUILD_WORKER_IMAGE", "registry.example/appam-builder:test")
    monkeypatch.delenv("ANDROID_BUILD_IMAGE_PULL_SECRET", raising=False)

    class Core:
        def __init__(self, phase="Bound", access_modes=None, error=None):
            self.phase = phase
            self.access_modes = access_modes or ["ReadWriteMany"]
            self.error = error

        def read_namespaced_persistent_volume_claim(self, name, namespace):
            assert name == "appam-android-build-data"
            assert namespace == "appam-builds"
            if self.error:
                raise self.error
            return SimpleNamespace(
                status=SimpleNamespace(phase=self.phase),
                spec=SimpleNamespace(access_modes=self.access_modes),
            )

    ready = KubernetesBuildExecutor(batch_api=object(), core_api=Core())
    assert ready.is_configured() is True
    assert ready.readiness_error == ""

    pending = KubernetesBuildExecutor(
        batch_api=object(), core_api=Core(phase="Pending")
    )
    assert pending.is_configured() is False
    assert "not Bound" in pending.readiness_error

    rwo_only = KubernetesBuildExecutor(
        batch_api=object(), core_api=Core(access_modes=["ReadWriteOnce"])
    )
    assert rwo_only.is_configured() is False
    assert "ReadWriteMany" in rwo_only.readiness_error

    denied = KubernetesBuildExecutor(
        batch_api=object(), core_api=Core(error=PermissionError("forbidden"))
    )
    assert denied.is_configured() is False
    assert "cannot verify" in denied.readiness_error


def test_executor_readiness_verifies_configured_image_pull_secret(monkeypatch):
    monkeypatch.setenv("ANDROID_BUILD_PVC_NAME", "appam-android-build-data")
    monkeypatch.setenv("ANDROID_BUILD_WORKER_IMAGE", "registry.example/appam-builder:test")
    monkeypatch.setenv("ANDROID_BUILD_IMAGE_PULL_SECRET", "appam-ghcr-pull")

    class Core:
        def __init__(self, secret_exists=True):
            self.secret_exists = secret_exists

        def read_namespaced_persistent_volume_claim(self, name, namespace):
            return SimpleNamespace(
                status=SimpleNamespace(phase="Bound"),
                spec=SimpleNamespace(access_modes=["ReadWriteMany"]),
            )

        def read_namespaced_secret(self, name, namespace):
            assert name == "appam-ghcr-pull"
            assert namespace == "appam-builds"
            if not self.secret_exists:
                raise RuntimeError("secret not found")
            return SimpleNamespace(metadata=SimpleNamespace(name=name))

    ready = KubernetesBuildExecutor(batch_api=object(), core_api=Core())
    assert ready.is_configured() is True

    missing = KubernetesBuildExecutor(
        batch_api=object(), core_api=Core(secret_exists=False)
    )
    assert missing.is_configured() is False
    assert "cannot verify" in missing.readiness_error


def test_build_service_liveness_does_not_depend_on_worker_readiness(client):
    c, _ = client
    response = c.get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "alive"
