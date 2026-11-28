"""Exercise POST Build API -> real Kind Worker Job -> verified APK download."""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
import zipfile
from io import BytesIO
from pathlib import Path

import jwt
from fastapi.testclient import TestClient


def build_snapshot(sample_root: Path) -> dict[str, dict[str, str]]:
    files: dict[str, dict[str, str]] = {}
    for path in sorted(sample_root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(sample_root).as_posix()
        if any(part in {".gradle", ".idea", "build"} for part in Path(relative).parts):
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files[relative] = {"content": content}
    required = {
        "settings.gradle.kts",
        "build.gradle.kts",
        "app/build.gradle.kts",
        "app/src/main/AndroidManifest.xml",
    }
    missing = required.difference(files)
    if missing:
        raise RuntimeError("Kotlin smoke project is incomplete: " + ", ".join(sorted(missing)))
    return files


def main() -> None:
    shared_root = Path(os.environ.get("APPAM_KIND_SHARED_DIR", "/tmp/appam-kind-shared")).resolve()
    sample_root = Path(os.environ.get(
        "APPAM_ANDROID_SAMPLE",
        "backend/android-build/samples/minimal-kotlin",
    )).resolve()
    if not sample_root.is_dir():
        raise RuntimeError(f"Android smoke project was not found: {sample_root}")

    # The Build API and the Worker Job share this hostPath-backed RWX test volume.
    # A zero umask ensures the non-root Worker (UID/GID 10001) can read the snapshot.
    os.umask(0)
    shared_root.mkdir(parents=True, exist_ok=True)
    secret = os.environ["IDENTITY_JWT_SECRET"]
    if len(secret) < 32:
        raise RuntimeError("The CI-only Identity JWT secret must contain at least 32 characters.")

    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("ANDROID_BUILD_DATA_DIR", str(shared_root))
    os.environ.setdefault("ANDROID_BUILD_K8S_NAMESPACE", "appam-builds")
    os.environ.setdefault("ANDROID_BUILD_PVC_NAME", "appam-android-build-data")
    os.environ.setdefault("ANDROID_BUILD_TIMEOUT_SECONDS", "900")
    os.environ.setdefault("ANDROID_BUILD_WORKER_IMAGE", "appam-android-builder:ci")
    os.environ.setdefault("ANDROID_BUILD_IMAGE_PULL_POLICY", "Never")

    import app as build_app

    build_app.DATA_ROOT = shared_root
    build_app.JWT_SECRET = secret
    snapshot = build_snapshot(sample_root)
    user_id = "kind-build-api-owner"
    project_id = "kind-build-api-project"
    version_id = "kind-build-api-version"
    access_token = jwt.encode(
        {
            "sub": user_id,
            "iss": "appam-identity",
            "iat": int(time.time()),
            "exp": int(time.time()) + 1800,
            "type": "access",
            "roles": ["user"],
        },
        secret,
        algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {access_token}"}

    async def fake_project_version(requested_project: str, requested_version: str, authorization: str):
        if requested_project != project_id or requested_version != version_id:
            raise RuntimeError("Build API requested an unexpected Project version.")
        if authorization != headers["Authorization"]:
            raise RuntimeError("Build API did not forward the caller's access token.")
        return {
            "id": version_id,
            "project_id": project_id,
            "files": snapshot,
        }

    # Only the external Projects API is isolated here. Auth, snapshot validation,
    # persistence, real Kubernetes scheduling, worker execution and APK delivery
    # all run through the production Build API code paths.
    build_app.fetch_project_version = fake_project_version

    with TestClient(build_app.app) as client:
        health = client.get("/health")
        if health.status_code != 200:
            raise RuntimeError(f"Build API health endpoint failed: {health.status_code}")
        health_data = health.json()
        if health_data.get("status") != "ok" or health_data.get("executor") != "kubernetes":
            raise RuntimeError("Build API does not have a configured Kubernetes executor: " + json.dumps(health_data))

        created = client.post(
            "/v1/builds",
            headers=headers,
            json={
                "project_id": project_id,
                "project_version_id": version_id,
                "platform": "android",
                "variant": "debug",
            },
        )
        if created.status_code != 202:
            raise RuntimeError(f"POST /v1/builds failed ({created.status_code}): {created.text}")
        build_id = created.json().get("id")
        if not build_id:
            raise RuntimeError("Build API did not return a build id.")

        deadline = time.monotonic() + int(os.environ.get("ANDROID_BUILD_TIMEOUT_SECONDS", "900")) + 120
        last_build: dict = {}
        while time.monotonic() < deadline:
            status = client.get(f"/v1/builds/{build_id}", headers=headers)
            if status.status_code != 200:
                raise RuntimeError(f"GET build status failed ({status.status_code}): {status.text}")
            last_build = status.json().get("build", {})
            state = last_build.get("status")
            print(f"KIND_BUILD_API_STATE={state}")
            if state == "succeeded":
                break
            if state in {"failed", "timed_out", "cancelled"}:
                logs = client.get(f"/v1/builds/{build_id}/logs", headers=headers)
                raise RuntimeError(
                    f"Build API job ended as {state}: {last_build.get('error')}\n"
                    f"Worker logs:\n{logs.json().get('logs', '')[-60000:]}"
                )
            time.sleep(5)
        else:
            logs = client.get(f"/v1/builds/{build_id}/logs", headers=headers)
            raise TimeoutError(
                f"Build API did not finish before the deadline.\n"
                f"Last status: {json.dumps(last_build)}\n"
                f"Worker logs:\n{logs.json().get('logs', '')[-60000:]}"
            )

        artifact = client.get(f"/v1/builds/{build_id}/artifact", headers=headers)
        if artifact.status_code != 200:
            raise RuntimeError(f"APK download failed ({artifact.status_code}): {artifact.text}")
        if not artifact.headers.get("content-type", "").startswith("application/vnd.android.package-archive"):
            raise RuntimeError("Build API returned an unexpected APK content type.")
        if not artifact.content:
            raise RuntimeError("Build API returned an empty APK.")

        digest = hashlib.sha256(artifact.content).hexdigest()
        if digest != last_build.get("artifact", {}).get("sha256"):
            raise RuntimeError("Downloaded APK SHA-256 did not match the Build API metadata.")
        if len(artifact.content) != last_build.get("artifact", {}).get("size_bytes"):
            raise RuntimeError("Downloaded APK size did not match the Build API metadata.")
        with zipfile.ZipFile(BytesIO(artifact.content)) as apk:
            bad_member = apk.testzip()
            if bad_member:
                raise RuntimeError(f"Downloaded APK ZIP integrity check failed at {bad_member}.")

        # Confirm that the Build API still enforces artifact ownership.
        other_user = jwt.encode(
            {
                "sub": "different-kind-build-owner",
                "iss": "appam-identity",
                "iat": int(time.time()),
                "exp": int(time.time()) + 600,
                "type": "access",
                "roles": ["user"],
            },
            secret,
            algorithm="HS256",
        )
        denied = client.get(
            f"/v1/builds/{build_id}/artifact",
            headers={"Authorization": f"Bearer {other_user}"},
        )
        if denied.status_code != 404:
            raise RuntimeError("Build API exposed the APK to a different owner.")

        result_path = Path(os.environ.get("GITHUB_OUTPUT", "/tmp/appam-build-api-smoke-output"))
        result_path.write_text(
            f"build_id={build_id}\n"
            f"apk_path={shared_root / build_id / 'output' / 'app-debug.apk'}\n"
            f"apk_sha256={digest}\n"
            f"apk_size_bytes={len(artifact.content)}\n",
            encoding="utf-8",
        )
        print("KIND_BUILD_API_E2E=passed")
        print(f"BUILD_ID={build_id}")
        print(f"APK_SIZE_BYTES={len(artifact.content)}")
        print(f"APK_SHA256={digest}")


if __name__ == "__main__":
    main()
