#!/usr/bin/env python3
"""Validate Android Runtime delivery, safe local mode and protected production rollout."""
from __future__ import annotations

from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
read = lambda p: (ROOT / p).read_text(encoding="utf-8")

manifest_docs = [x for x in yaml.safe_load_all(read("backend/android-runtime/kubernetes/deployment.yaml")) if x]
manifest = {x["kind"]: x for x in manifest_docs}
ns = manifest["Namespace"]["metadata"]
labels = ns.get("labels", {})
assert labels.get("pod-security.kubernetes.io/enforce") == "privileged"
assert labels.get("pod-security.kubernetes.io/audit") == "baseline"
deployment = manifest["Deployment"]
pod = deployment["spec"]["template"]["spec"]
assert deployment["spec"]["replicas"] == 1
assert pod["nodeSelector"].get("appam.io/kvm") == "true"
assert pod["securityContext"]["seccompProfile"]["type"] == "Unconfined"
assert any(x.get("name") == "appam-ghcr-pull" for x in pod["imagePullSecrets"])
container = pod["containers"][0]
assert pod["automountServiceAccountToken"] is False
assert container["securityContext"]["privileged"] is True
assert container["env"]
env = {x["name"]: x.get("value") for x in container["env"]}
assert env["APP_ENV"] == "production"
assert env["BUILD_URL"] == "http://android-build.appam-builds.svc.cluster.local:8005"
assert "ANDROID_RUNTIME_ALLOW_SOFTWARE_ACCELERATION" not in env
assert "ANDROID_RUNTIME_ACCELERATOR" not in env
assert any(x.get("name") == "kvm" and x.get("mountPath") == "/dev/kvm" for x in container["volumeMounts"])
assert any(x.get("name") == "kvm" and x.get("hostPath", {}).get("type") == "CharDevice" for x in pod["volumes"])
assert container["readinessProbe"]["httpGet"]["path"] == "/health"
assert container["livenessProbe"]["httpGet"]["path"] == "/health/live"

compose = yaml.safe_load(read("backend/compose.yaml"))
services = compose["services"]
kvm = services["android-runtime"]
software = services["android-runtime-software"]
assert kvm["profiles"] == ["android-runtime"]
assert kvm["devices"] == ["/dev/kvm:/dev/kvm:rwm"]
assert "seccomp=unconfined" in kvm["security_opt"]
assert kvm["environment"]["BUILD_URL"] == "http://android-build:8005"
assert software["profiles"] == ["android-runtime-software"]
assert "devices" not in software
assert software["environment"]["APP_ENV"] == "development"
assert software["environment"]["ANDROID_RUNTIME_ALLOW_SOFTWARE_ACCELERATION"] == "true"
assert software["environment"]["ANDROID_RUNTIME_ACCELERATOR"] == "software"
assert "android-runtime" in software["networks"]["default"]["aliases"]
assert services["gateway"]["environment"]["ANDROID_RUNTIME_URL"] == "http://android-runtime:8008"

runtime_source = read("backend/android-runtime/app.py")
assert 'if acceleration == "software"' in runtime_source
assert 'env["ANDROID_I_WANT_MY_TCG"] = "yes"' in runtime_source
assert 'env.pop("ANDROID_I_WANT_MY_TCG", None)' in runtime_source

production = read(".github/workflows/deploy-android-runtime-production.yml")
assert "runtime-health.json" in production and '"kvm":true' in production
for token in (
    "workflow_dispatch:",
    "environment: production",
    "if: inputs.confirm == 'deploy-production'",
    "secrets.KUBE_CONFIG_B64",
    "secrets.IDENTITY_JWT_SECRET",
    "secrets.GHCR_READ_TOKEN",
    "secrets.GHCR_USERNAME",
    "appam.io/kvm=true",
    "kubectl rollout status deployment/android-runtime",
):
    assert token in production, f"Production workflow missing protected deploy requirement: {token}"

ci = read(".github/workflows/ci.yml")
assert "cancel-in-progress: true" in ci
assert "push:\\n    branches: [main]" in ci
assert "pull_request:\\n    branches: [main]" in ci

pages = read(".github/workflows/pages.yml")
assert "branches: [main]" in pages
assert "if: github.ref == 'refs/heads/main'" in pages

cleanup_script = read("scripts/cancel_stale_appam_ci_runs.ps1")
assert "gh pr view 1" in cleanup_script
assert "gh run cancel" in cleanup_script
assert "run.event -eq " + '"pull_request"' in cleanup_script
assert "run.headSha -eq $KeepHeadSha" in cleanup_script

node_probe = read("scripts/prepare_android_kvm_node.sh")
assert "test -c /dev/kvm" in node_probe
assert "kubectl label node" in node_probe
assert node_probe.index("test -c /dev/kvm") < node_probe.index("kubectl label node")

print("Android Runtime production delivery, KVM node preparation, CI de-duplication and local software profile validation passed.")
