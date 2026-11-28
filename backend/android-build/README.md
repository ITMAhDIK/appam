# Android Build Service

The service turns an immutable Project & Workspace version into a downloadable debug APK. It never executes generated Gradle code inside the API container. Each build is a short-lived Kubernetes Job that runs the dedicated Android SDK/Gradle worker image.

## API

All endpoints require an Identity access token in `Authorization: Bearer <token>`.

- `POST /v1/builds` — enqueue a build for an owned project version.
- `GET /v1/builds` — list the caller's builds.
- `GET /v1/builds/{build_id}` — read build status and artifact metadata.
- `GET /v1/builds/{build_id}/logs` — read the build worker log.
- `GET /v1/builds/{build_id}/artifact` — download the generated APK after success.
- `DELETE /v1/builds/{build_id}` — cancel a queued/running build.
- `GET /health` — report API and executor readiness.

Create request:

```json
{
  "project_id": "project-id",
  "project_version_id": "immutable-version-id",
  "platform": "android",
  "variant": "debug"
}
```

The service forwards the caller's token to Project & Workspace and fetches that exact immutable snapshot. It rejects unsafe paths, environment files, local SDK properties, signing keys, oversized files and oversized snapshots before scheduling a Job.

Example response:

```json
{
  "id": "build-uuid",
  "project_id": "project-id",
  "project_version_id": "immutable-version-id",
  "variant": "debug",
  "status": "queued",
  "artifact": null,
  "error": null
}
```

Clients should poll `GET /v1/builds/{build_id}` until the status is `succeeded`, `failed`, `timed_out` or `cancelled`. On success, the response includes `artifact.download_url`, `artifact.size_bytes` and the SHA-256 digest. The download endpoint rechecks the artifact digest and enforces build-owner isolation.

## Build toolchain

The worker image pins:
- JDK 17.
- Android command-line tools revision 15859902, verified with Google's published SHA-256.
- Android platform 36 and Build Tools 36.0.0.
- Gradle 9.6.0.
- Android Gradle Plugin 9.4.0 for the Appam smoke-test project.

AGP 9.4.0 requires Gradle 9.6.0, SDK Build Tools 36.0.0 and JDK 17. AGP 9+ includes built-in Kotlin support; generated Appam projects should not also apply `org.jetbrains.kotlin.android`. The current builder supports one application-module `debug` APK per build. Release builds are deliberately rejected until an audited signing service and per-application signing workflow are implemented.

## Isolation and limits

Kubernetes Jobs use:
- A dedicated namespace with the Pod Security `restricted` profile.
- A non-root UID, RuntimeDefault seccomp, all Linux capabilities dropped, no privilege escalation and a read-only container root filesystem.
- No mounted Kubernetes service-account token, no host network/PID/IPC, no hostPath volumes and no application/provider secrets.
- A per-build PVC subPath, short-lived scratch storage, CPU/memory/ephemeral-storage limits, backoffLimit 0 and a hard active deadline.
- Owner-scoped build records and artifacts, two active builds per user and ten builds per user per 24 hours by default.

Gradle requires outbound HTTPS to resolve plugins and application dependencies. The included NetworkPolicy blocks ingress and non-HTTPS egress, but HTTPS is still broad; production clusters must enforce an egress gateway/allowlist limited to approved Google Maven and Maven Central (or an internal artifact mirror), and exclude cluster/private address ranges. Do not treat a port-only policy as a complete domain allowlist.

## Kubernetes deployment

The production path is automated by `.github/workflows/deploy-android-build-production.yml`:

1. Create a protected GitHub Environment named `production` and add `KUBE_CONFIG_B64`, `IDENTITY_JWT_SECRET` (the exact same signing secret used by Identity), `GHCR_USERNAME` and a `GHCR_READ_TOKEN` with `read:packages`.
2. Merge the reviewed feature branch to the default branch after CI passes, then run **Deploy Android Build to Production** from GitHub Actions and explicitly select `deploy-production`.
3. The workflow builds immutable API and Worker images, creates `appam-runtime-secret` and `appam-ghcr-pull` in namespace `appam-builds`, applies the Kubernetes manifests, waits for both PVCs to become Bound, and checks Build API readiness.
4. The cluster needs a default StorageClass. It must support `ReadWriteMany` for source snapshots/APK artifacts; the controller database PVC uses `ReadWriteOnce`. The Projects Service must be reachable at `http://projects.appam.svc.cluster.local:8003`.
5. The workflow updates the selected Gateway Deployment's `BUILD_URL` to `http://android-build.appam-builds.svc.cluster.local:8005`. The Gateway must allow the exact frontend HTTPS origin in `GATEWAY_ALLOWED_ORIGINS`.

The API uses one replica while its build metadata database is SQLite. SQLite lives on the controller-only ReadWriteOnce claim; source snapshots and APK artifacts live on a separate ReadWriteMany claim mounted by the controller and each ephemeral worker Job. Before horizontal API scaling, migrate build metadata to PostgreSQL and artifact data to object storage.

## Local development

`docker compose up --build android-build` starts the API, but its health status remains `degraded` unless it can access a Kubernetes cluster and the shared build PVC. Set `KUBECONFIG` / a local Kubernetes context and configure the PVC and worker image to run actual isolated builds. The local Gateway overrides `BUILD_URL` for Docker network DNS. There is intentionally no unsafe in-process Gradle fallback.

## CI

The Appam CI suite tests authentication, ownership, request validation, job security settings, job status, cancellation and artifact delivery. A separate Android integration job installs JDK 17, SDK 36 and Gradle 9.6.0, invokes the same worker entrypoint against a minimal Kotlin app, and uploads the APK as a workflow artifact. CI does not rely on a mocked APK for the Gradle integration step.
