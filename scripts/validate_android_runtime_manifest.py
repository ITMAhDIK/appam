#!/usr/bin/env python3
"""Validate Android Runtime Kubernetes and Compose isolation contracts."""
from __future__ import annotations

from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
manifest_path = ROOT / "backend/android-runtime/kubernetes/deployment.yaml"
compose_path = ROOT / "backend/compose.yaml"

documents = [item for item in yaml.safe_load_all(manifest_path.read_text(encoding="utf-8")) if item]
by_kind = {item["kind"]: item for item in documents}
assert set(by_kind) == {"Namespace", "PersistentVolumeClaim", "Deployment", "Service"}

deployment = by_kind["Deployment"]
assert deployment["metadata"]["namespace"] == "appam-runtime"
spec = deployment["spec"]
assert spec["replicas"] == 1, "Runtime currently owns process-local emulator handles and must remain single replica."
pod = spec["template"]["spec"]
assert pod["nodeSelector"].get("appam.io/kvm") == "true"
container = pod["containers"][0]
assert container["name"] == "android-runtime"
assert container["securityContext"].get("privileged") is True
assert any(
    volume.get("hostPath", {}).get("path") == "/dev/kvm"
    and volume.get("hostPath", {}).get("type") == "CharDevice"
    for volume in pod["volumes"]
), "Runtime must receive the host KVM character device."
assert any(
    mount.get("mountPath") == "/dev/kvm" and mount.get("name") == "kvm"
    for mount in container["volumeMounts"]
)
assert any(env.get("name") == "BUILD_URL" for env in container["env"])
assert container["readinessProbe"]["httpGet"]["path"] == "/health"
assert container["livenessProbe"]["httpGet"]["path"] == "/health/live"

compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
services = compose["services"]
runtime = services["android-runtime"]
assert runtime["profiles"] == ["android-runtime"]
assert runtime["build"] == "./android-runtime"
assert services["android-build"]["build"] == "./android-build"
assert runtime["devices"] == ["/dev/kvm:/dev/kvm:rwm"]
assert "seccomp=unconfined" in runtime["security_opt"]
assert "android-build" in runtime["depends_on"]
assert runtime["environment"]["BUILD_URL"] == "http://android-build:8005"
assert services["gateway"]["environment"]["ANDROID_RUNTIME_URL"] == "http://android-runtime:8008"

print("Android Runtime microservice isolation and KVM deployment manifests passed.")
