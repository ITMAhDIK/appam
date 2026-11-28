"""Submit the actual Android worker image as a Kubernetes Job and verify its APK."""
from __future__ import annotations
import hashlib
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

from kube_executor import BuildExecutorError, KubernetesBuildExecutor

def main():
    shared = Path(os.environ.get("APPAM_KIND_SHARED_DIR", "/tmp/appam-kind-shared")).resolve()
    sample = Path(os.environ.get("APPAM_ANDROID_SAMPLE", "backend/android-build/samples/minimal-kotlin")).resolve()
    build_id = uuid.uuid4().hex
    root = shared / build_id
    source = root / "source"
    output = root / "output"
    root.mkdir(parents=True)
    shutil.copytree(sample, source)
    output.mkdir()
    for current, dirs, files in os.walk(root):
        os.chmod(current, 0o777)
        for name in files:
            os.chmod(Path(current) / name, 0o666)

    os.environ.setdefault("ANDROID_BUILD_K8S_NAMESPACE", "appam-builds")
    os.environ.setdefault("ANDROID_BUILD_PVC_NAME", "appam-android-build-data")
    os.environ.setdefault("ANDROID_BUILD_TIMEOUT_SECONDS", "900")
    os.environ.setdefault("ANDROID_BUILD_WORKER_IMAGE", "appam-android-builder:ci")
    os.environ.setdefault("ANDROID_BUILD_IMAGE_PULL_POLICY", "Never")
    executor = KubernetesBuildExecutor()
    job_name = executor.submit(build_id, "debug")
    deadline = time.monotonic() + int(os.getenv("ANDROID_BUILD_TIMEOUT_SECONDS", "900")) + 60
    last_state = "queued"
    while time.monotonic() < deadline:
        observation = executor.inspect(job_name)
        last_state = observation.get("state", "unknown")
        if last_state in ("succeeded", "failed", "timed_out", "not_found"):
            break
        time.sleep(5)
    else:
        executor.cancel(job_name)
        raise RuntimeError("Kubernetes Gradle Job exceeded the smoke-test deadline.")
    if last_state != "succeeded":
        try:
            logs = executor.logs(job_name)
        except Exception:
            logs = "Worker logs unavailable."
        print(logs[-60000:], file=sys.stderr)
        raise RuntimeError(f"Kubernetes Gradle Job did not succeed: {last_state}")
    apk = output / "app-debug.apk"
    if not apk.is_file() or apk.stat().st_size <= 0:
        raise RuntimeError("Kubernetes Job completed without a non-empty APK.")
    digest = hashlib.sha256(apk.read_bytes()).hexdigest()
    result = Path(os.getenv("GITHUB_OUTPUT", "/tmp/appam-kind-smoke-output"))
    result.write_text(f"build_id={build_id}\napk_path={apk}\napk_sha256={digest}\n", encoding="utf-8")
    print(f"KIND_WORKER_BUILD=passed")
    print(f"APK_SIZE_BYTES={apk.stat().st_size}")
    print(f"APK_SHA256={digest}")
    print(f"APK_PATH={apk}")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"KIND_WORKER_BUILD=failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1)
