# Appam Android Runtime Service

This is a separate microservice from `android-build`. The Build Service produces APK artifacts; this service owns KVM-backed Android Emulator processes, installs and launches APKs, streams real emulator frames, and forwards touch gestures to ADB. It does not move runtime responsibilities into Gateway, Preview, or Orchestrator.

## Local Docker

A production Runtime requires a Linux KVM node. For local development on Windows/macOS or Linux without `/dev/kvm`, use the explicit software-emulation Compose profile below. Software mode still boots the Android Emulator and runs the APK, but is slower and is rejected whenever `APP_ENV=production`.

```bash
docker compose -f backend/compose.yaml --profile android-runtime-software up -d --build android-runtime-software gateway
curl http://localhost:8080/api/runtime/v1/runtime/capabilities
```

Set `IDENTITY_JWT_SECRET` to the same secret used by Identity. The `android-runtime-software` profile explicitly enables TCG software acceleration for local development. On a Linux machine with KVM, use `--profile android-runtime` and `android-runtime` instead. Do not enable software acceleration in production.

## Kubernetes node preparation

1. Provision a Linux worker with Intel VT-x or AMD-V exposed to the host and the KVM kernel module loaded.
2. Confirm `/dev/kvm` exists and is readable/writable by the container runtime.
3. Label only that worker: `kubectl label node <node-name> appam.io/kvm=true`. Add the matching `appam.io/kvm:NoSchedule` taint if dedicated placement is required.
4. Build and publish `ghcr.io/itmahdik/appam-android-runtime:<tag>`, create the `appam-runtime-secrets` Secret with key `identity-jwt-secret` containing the exact Identity JWT secret, then review and apply `kubernetes/deployment.yaml`.
5. Configure Gateway's `ANDROID_RUNTIME_URL` as `http://android-runtime.appam-runtime.svc.cluster.local:8008`. Configure Runtime's `BUILD_URL` as `http://android-build.appam-builds.svc.cluster.local:8005` because Build Service runs in the separate `appam-builds` namespace. Set Runtime's `BUILD_URL` to the Build API's Kubernetes DNS name; for example, use `http://android-build.<build-namespace>.svc.cluster.local:8005` when Build Service is in a different namespace.

The Deployment intentionally uses one replica and a ReadWriteOnce data claim because active emulator process handles are owned by that Runtime Service instance. Do not scale it horizontally until session scheduling and shared state are moved to a dedicated runtime coordinator. The privileged KVM mount is limited to this service and should only be used on a dedicated, trusted node pool.

## API contract

- `GET /v1/runtime/capabilities`: reports all emulator capabilities as true only when the Emulator binary, ADB, AVD Manager, AAPT, Android 36 x86_64 Google APIs system image, readable/writable `/dev/kvm`, and `emulator -accel-check` are all healthy.
- `POST /v1/runtime/sessions`: accepts `{project_id, build_id}` JSON and requires a valid Identity access token. Runtime then calls the owner-scoped Build Service with that same token, verifies project identity, successful state, artifact size and SHA-256, and downloads the artifact itself. Clients cannot upload arbitrary APKs or forge build IDs.
- `GET /v1/runtime/sessions/{id}` and `DELETE /v1/runtime/sessions/{id}`: owner-scoped session status and stop.
- `WS /v1/runtime/sessions/{id}/stream`: binary JPEG frames and JSON `tap`/`swipe` commands. The browser sends the Identity access token in the first WebSocket data message; no bearer token is put in the URL or handshake headers, and the service sends no frames before authentication succeeds.

Every session gets a distinct AVD, emulator port, APK installation and ADB serial. APK size, active sessions, per-user sessions, boot time and touch coordinates are bounded. After a stream disconnect, the Emulator is retained for a 5-minute reconnect grace period and then automatically stopped. On service restart, in-memory Emulator processes are not considered recoverable; persisted active sessions are marked `interrupted`.

## Validation

`tests/test_runtime.py` covers the capability fail-closed contract, authentication, session ownership, normalized touch bounds and rejection without KVM. The repository CI builds the Android Build API, Runtime and Gateway images, starts the Runtime with the host KVM device, and uses a real Kotlin APK plus a CI-owned Build Service record to verify owner-scoped artifact download, SHA-256 integrity, Emulator boot, install, Activity launch, JPEG streaming through Gateway, tap, swipe and teardown. The Kubernetes manifest is prepared but has not been applied; publish the Runtime image and prepare a KVM-capable node before applying it.
