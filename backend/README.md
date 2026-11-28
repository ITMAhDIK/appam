# Backend services

Independently deployable FastAPI services for Appam.

## Run locally

```bash
docker compose up --build
```

Gateway: http://localhost:8080/health  
Identity: http://localhost:8001/health  
Orchestrator: http://localhost:8002/health  
Projects: http://localhost:8003/health  
Billing: http://localhost:8004/health  
Android Build: http://localhost:8005/health  
Preview Engine: http://localhost:8006/health  
Admin API: routed only through Gateway at http://localhost:8080/api/admin/

## Service status

- **Identity:** signup, OTP verification delivery adapters (Kavenegar SMS / SMTP email), resend cooldown, login, JWT access tokens, rotating refresh tokens, password recovery, refresh-session revocation, roles and administrator controls. Real delivery requires server-side provider credentials. See `identity/README.md`.
- **Project & Workspace:** authenticated project CRUD, owner isolation, workspace file CRUD, path validation, size/file-count limits, automatic immutable snapshots, version history, restore, atomic idempotent batch writes, SQLite WAL durability and verified online backup. See `projects/README.md`.
- **Orchestrator:** server-managed OpenAI-compatible provider adapter, approval-gated Product/Architect/UIUX planning, post-approval Developer/QA/Debugger/Release execution, owner-scoped plan history and idempotent workspace application. See `orchestrator/README.md`.
- **Android Build:** authenticated build API, immutable workspace snapshot retrieval, isolated Kubernetes Gradle Jobs, resource limits, build logs/status, APK integrity checks and owner-scoped download. See `android-build/README.md`.
- **Preview Engine:** owner-scoped live preview sessions, validated `appam.preview.json` rendering, responsive phone/tablet documents, automatic workspace-version synchronization over authenticated SSE, session expiry and a sandboxed Studio iframe. This is a declarative design preview, not a native Android emulator/runtime. See `preview/README.md`.
- **Billing:** server-side Zarinpal v4 payment creation and verification, Rial plan catalog, owner-scoped orders and subscriptions, wallet top-ups, wallet-paid subscriptions, idempotency and a transactional wallet ledger. Live merchant transactions and production financial compliance remain deployment tasks. See `billing/README.md`.
- **Admin:** operator dashboard for users/roles, AI model routing, Rial plan pricing, API token/cost metering, all-user project inventory and administrator audit trail. It revalidates administrator roles through Identity and uses internal service tokens for Projects/Billing. See `admin/README.md`.
- **Gateway:** allowlisted Billing REST/callback, Preview Engine REST/SSE and Admin REST routes; internal Admin service endpoints are never exposed through the public Gateway.

## Android Build

The Android Build API is included in Docker Compose, but local Compose does not create a Kubernetes cluster or the shared ReadWriteMany PVC. In that mode `/health` reports `degraded` until a Kubernetes executor and worker image are reachable. Deploy the controller and isolated worker using `android-build/kubernetes/runtime.yaml`; publish both images using `.github/workflows/android-build-images.yml`.

The build endpoint accepts an owned `project_id` and immutable `project_version_id`. It retrieves that exact snapshot through Project & Workspace using the caller's bearer token, writes the source into a per-build shared-volume directory, then schedules a restricted Kubernetes Job. The worker runs JDK 17, Gradle 9.6.0, Android SDK 36 and AGP 9.4.0. The current release produces one signed debug APK; release signing remains disabled until a managed signing service exists.

## Important production qualifications

Set `ADMIN_INTERNAL_TOKEN` to a private random value of at least 32 characters before deployment. The development placeholder is rejected in production by Admin, Projects and Billing. Provider keys remain server-side; do not enter them into Admin UI.
  
Green unit/API CI tests do not prove live SMS delivery, live AI provider credentials, or production data-tier readiness. Configure Kavenegar/SMTP secrets and run the live AI provider smoke script. PostgreSQL/Alembic, Redis-backed distributed throttling, object storage, asymmetric JWT/JWKS, gateway policies and Studio integration remain production work. SQLite WAL is single-instance durability, not a horizontally scalable data tier.

Do not expose the development Compose stack directly to the public internet.