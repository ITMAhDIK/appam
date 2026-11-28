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

1. Build and publish both images with `.github/workflows/android-build-images.yml`. The workflow publishes the API and worker images to GHCR for this branch.
2. Create the `appam-runtime-secret` Secret in namespace `appam-builds` with key `identity-jwt-secret` matching Identity's signing secret. Configure GHCR `imagePullSecrets` if the packages are private.
3. Configure the `appam-android-build-data` PVC with a StorageClass that supports ReadWriteMany. The separate `appam-android-build-db` claim is ReadWriteOnce and keeps the SQLite WAL database off the shared volume.
4. Confirm the Projects service is reachable at `http://projects.appam.svc.cluster.local:8003`, or change `PROJECTS_URL` in `kubernetes/runtime.yaml`.
5. Apply `kubectl apply -f backend/android-build/kubernetes/runtime.yaml`.
6. Ensure cluster egress policy restricts worker traffic to the approved artifact repositories.

The API uses one replica while its build metadata database is SQLite. SQLite lives on the controller-only ReadWriteOnce claim; source snapshots and APK artifacts live on a separate ReadWriteMany claim mounted by the controller and each ephemeral worker Job. Before horizontal API scaling, migrate build metadata to PostgreSQL and artifact data to object storage.

## Local development

`docker compose up --build android-build` starts the API, but its health status remains `degraded` unless it can access a Kubernetes cluster and the shared build PVC. Set `KUBECONFIG` / a local Kubernetes context and configure the PVC and worker image to run actual isolated builds. There is intentionally no unsafe in-process Gradle fallback.

## CI

The Appam CI suite tests authentication, ownership, request validation, job security settings, job status, cancellation and artifact delivery. A separate Android integration job installs JDK 17, SDK 36 and Gradle 9.6.0, invokes the same worker entrypoint against a minimal Kotlin app, and uploads the APK as a workflow artifact. CI does not rely on a mocked APK for the Gradle integration step.
