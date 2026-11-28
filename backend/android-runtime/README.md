# Appam Android Runtime Service

This is a separate microservice from `android-build`. The Build Service produces APK artifacts; this service owns KVM-backed Android Emulator processes, installs and launches APKs, streams real emulator frames, and forwards touch gestures to ADB. It does not move runtime responsibilities into Gateway, Preview, or Orchestrator.

## Local Docker

A production Runtime requires a Linux KVM node. For local development on an x86_64 Windows/Linux host using Docker Desktop/WSL2 or Docker Engine without `/dev/kvm`, use the explicit software-emulation Compose profile below. Software mode still boots the Android Emulator and runs the APK, but is very slow and is rejected whenever `APP_ENV=production`.

```bash
docker compose -f backend/compose.yaml --profile android-runtime-software up -d --build android-runtime-software gateway
curl http://localhost:8080/api/runtime/v1/runtime/capabilities
```

Set `IDENTITY_JWT_SECRET` to the same secret used by Identity. The `android-runtime-software` profile explicitly enables TCG software acceleration for local development. On a Linux x86_64 machine with KVM, use `--profile android-runtime` and `android-runtime` instead. Do not enable software acceleration in production. This changes only the Emulator acceleration requirement: the independent Android Build Service still needs its configured worker executor (Kubernetes in the current Build Service deployment) to produce a new APK. Runtime accepts only a successful, owner-scoped Build artifact and never builds APKs itself.

## GitHub Actions queue recovery

The CI workflow now uses one concurrency group per feature branch, keeps only the newest PR run, and no longer starts a separate Pages deployment from feature branches. Runs queued before that change are not automatically rewritten with the new concurrency settings.

To clear those stale queued runs without cancelling the current PR validation or touching main, run this from PowerShell with GitHub CLI authenticated for Actions write access:

\`\`\`powershell
./scripts/cancel_stale_appam_ci_runs.ps1 -KeepHeadSha 988d5bd5545b859ba0bbcec8982cd04542fcb1a0
\`\`\`

The script keeps the Appam CI run for the specified commit, cancels older queued CI runs and any obsolete feature-branch Pages run, and does not change completed runs or repository content. Replace the SHA with the current PR head if it has advanced.

## Kubernetes node preparation

1. Provision a Linux worker with Intel VT-x or AMD-V exposed to the host and the KVM kernel module loaded.
2. Confirm `/dev/kvm` exists and is readable/writable by the container runtime.
3. Run `scripts/prepare_android_kvm_node.sh <node-name>` against the intended cluster. It verifies `/dev/kvm` from a privileged probe scheduled on that exact worker, then applies the `appam.io/kvm=true` label and `appam.io/kvm=true:NoSchedule` taint.
4. Use the protected `Deploy Android Runtime to Production` workflow after configuring the `production` Environment secrets below. The workflow builds the immutable image, creates the `appam-runtime-secrets` and `appam-ghcr-pull` Secrets, and applies `kubernetes/deployment.yaml`.
5. Configure Gateway's `ANDROID_RUNTIME_URL` as `http://android-runtime.appam-runtime.svc.cluster.local:8008`. Runtime's `BUILD_URL` is already set to `http://android-build.appam-builds.svc.cluster.local:8005`, matching the separate Build Service namespace.

The Deployment intentionally uses one replica and a ReadWriteOnce data claim because active emulator process handles are owned by that Runtime Service instance. Do not scale it horizontally until session scheduling and shared state are moved to a dedicated runtime coordinator. The privileged KVM mount is limited to this service and should only be used on a dedicated, trusted node pool.

## Production rollout

The repository provides a protected manual workflow at `.github/workflows/deploy-android-runtime-production.yml`. It builds and publishes the immutable Runtime image, verifies a Ready node labelled `appam.io/kvm=true`, creates the Identity and GHCR pull secrets, deploys the Runtime Service, updates the existing Gateway Deployment to route to it, and checks that Production reports `kvm=true`.

Before enabling the GitHub Actions `production` environment, add these environment secrets:

- `KUBE_CONFIG_B64`: base64-encoded kubeconfig for the intended Production cluster, with permission to create/update the Runtime namespace, PVC, Service, Deployment and Secrets, and update the Gateway Deployment
- `IDENTITY_JWT_SECRET`: the exact same signing secret used by the Production Identity service (at least 32 characters)
- `GHCR_USERNAME`: GitHub account with package read access
- `GHCR_READ_TOKEN`: a token with `read:packages` for nodes to pull the private Runtime image

Configure required reviewers on the GitHub `production` environment. Verify a KVM node first by running `scripts/prepare_android_kvm_node.sh <node-name>` from a workstation with the target Production kubeconfig. The script schedules a privileged probe on that exact node, verifies that `/dev/kvm` is a readable/writable character device, and only then applies the node label and taint. The deployment workflow fails closed if no Ready KVM-labelled node or existing Build/Gateway Service is present.

To deploy, run the manual `Deploy Android Runtime to Production` workflow and explicitly select `deploy-production`. Because GitHub's Actions UI exposes the `Run workflow` button only after a `workflow_dispatch` workflow exists on the default branch, merge this PR after CI is green before launching that workflow from `main`. This repository change does not contain your cluster kubeconfig or Production Identity/GHCR secrets, so no Production resource is changed merely by merging the workflow.

## API contract

- `GET /v1/runtime/capabilities`: reports hardware acceleration separately from emulator readiness. In Production, the Emulator binary, ADB, AVD Manager, AAPT, Android 36 x86_64 Google APIs system image, readable/writable `/dev/kvm`, and `emulator -accel-check` must all pass. In Development, TCG software mode is available only when explicitly enabled; Android Emulator 37.3+ also receives `ANDROID_I_WANT_MY_TCG=yes` in that mode.
- `POST /v1/runtime/sessions`: accepts `{project_id, build_id}` JSON and requires a valid Identity access token. Runtime then calls the owner-scoped Build Service with that same token, verifies project identity, successful state, artifact size and SHA-256, and downloads the artifact itself. Clients cannot upload arbitrary APKs or forge build IDs.
- `GET /v1/runtime/sessions/{id}` and `DELETE /v1/runtime/sessions/{id}`: owner-scoped session status and stop.
- `WS /v1/runtime/sessions/{id}/stream`: binary JPEG frames and JSON `tap`/`swipe` commands. The browser sends the Identity access token in the first WebSocket data message; no bearer token is put in the URL or handshake headers, and the service sends no frames before authentication succeeds.

Every session gets a distinct AVD, emulator port, APK installation and ADB serial. APK size, active sessions, per-user sessions, boot time and touch coordinates are bounded. After a stream disconnect, the Emulator is retained for a 5-minute reconnect grace period and then automatically stopped. On service restart, in-memory Emulator processes are not considered recoverable; persisted active sessions are marked `interrupted`.

## Validation

`tests/test_runtime.py` covers the capability fail-closed contract, explicit development TCG opt-in, Production KVM-only policy, WebSocket authentication, session ownership, artifact SHA-256 validation, normalized touch bounds and rejection when acceleration is unavailable. The repository CI builds the Android Build API, Runtime and Gateway images, starts the Runtime with the host KVM device, and uses a real Kotlin APK plus a CI-owned Build Service record to verify owner-scoped artifact download, SHA-256 integrity, Emulator boot, install, Activity launch, JPEG streaming through Gateway, tap, swipe and teardown. The Kubernetes manifest is prepared but has not been applied; publish the Runtime image and prepare a KVM-capable node before applying it.
