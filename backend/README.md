# Backend services

Independently deployable FastAPI services for Appam.

## Run locally

```bash
docker compose up --build
```

Public/local entry point: http://localhost:8080/health  
All service containers (Identity, Projects, Orchestrator, Billing, Android Build, Preview and Admin) are private to the Docker network. Only the Gateway publishes a host port. Admin API is routed only through Gateway at http://localhost:8080/api/admin/.

## Service status

- **Identity:** signup, OTP verification delivery adapters (Kavenegar SMS / SMTP email), resend cooldown, login, JWT access tokens, rotating refresh tokens, password recovery, refresh-session revocation, roles and administrator controls. Real delivery requires server-side provider credentials. See `identity/README.md`.
- **Project & Workspace:** authenticated project CRUD, owner isolation, workspace file CRUD, path validation, size/file-count limits, automatic immutable snapshots, version history, restore, atomic idempotent batch writes, SQLite WAL durability and verified online backup. See `projects/README.md`.
- **Orchestrator:** server-managed OpenAI-compatible provider adapter, approval-gated Product/Architect/UIUX planning, post-approval Developer/QA/Debugger/Release execution, owner-scoped plan history and idempotent workspace application. See `orchestrator/README.md`.
- **Android Build:** authenticated build API, immutable workspace snapshot retrieval, isolated Kubernetes Gradle Jobs, resource limits, build logs/status, APK integrity checks and owner-scoped download. See `android-build/README.md`.
- **Preview Engine:** owner-scoped live preview sessions, validated `appam.preview.json` rendering, responsive phone/tablet documents, automatic workspace-version synchronization over authenticated SSE, session expiry and a sandboxed Studio iframe. This is a declarative design preview, not a native Android emulator/runtime. See `preview/README.md`.
- **Billing:** server-side Zarinpal v4 payment creation and verification, Rial plan catalog, owner-scoped orders and subscriptions, wallet top-ups, wallet-paid subscriptions, idempotency and a transactional wallet ledger. Live merchant transactions and production financial compliance remain deployment tasks. See `billing/README.md`.
- **Admin:** operator dashboard for users/roles, AI model routing, Rial plan pricing, API token/cost metering, all-user project inventory and administrator audit trail. It revalidates administrator roles through Identity and uses internal service tokens for Projects/Billing. See `admin/README.md`.
- **Gateway:** allowlisted Identity authentication, Project CRUD/workspace/version APIs, Orchestrator plans/approval/revisions, Android Build status/logs/artifact APIs, Billing REST/callback, Preview Engine REST/SSE and Admin REST routes. Internal Admin, metering and provider routes are never exposed through the public Gateway.

## Android Build

The Android Build API is included in Docker Compose, but local Compose does not create a Kubernetes cluster or the shared ReadWriteMany PVC. In that mode `/health` reports `degraded` until a Kubernetes executor and worker image are reachable. Deploy the controller and isolated worker using `android-build/kubernetes/runtime.yaml`; publish both images using `.github/workflows/android-build-images.yml`.

The build endpoint accepts an owned `project_id` and immutable `project_version_id`. It retrieves that exact snapshot through Project & Workspace using the caller's bearer token, writes the source into a per-build shared-volume directory, then schedules a restricted Kubernetes Job. The worker runs JDK 17, Gradle 9.6.0, Android SDK 36 and AGP 9.4.0. The current release produces one signed debug APK; release signing remains disabled until a managed signing service exists.

## Website authentication and user database

The public website calls Identity, Projects, Orchestrator, Preview and Android Build through the API Gateway; browser code never connects directly to service databases. The Identity service owns user credentials and sessions in PostgreSQL 16 (the persistent `identity_db_data` volume). A one-shot `identity-migrate` service creates the schema and migrates any former SQLite account data before the Identity API and Gateway are allowed to start. Projects remain owned by the separate Project & Workspace service and its own persistent database boundary, as expected in a microservice architecture.

The landing page supports email or Iranian mobile signup, Argon2id password hashing, contact OTP verification, resend cooldown, login, automatic access-token refresh, logout, password reset and owner-scoped project creation. Project planning calls the managed AI Orchestrator; after explicit approval, the execution agents write generated files to the Workspace. Studio opens the project Preview Engine and submits APK builds through the Gateway. Development/test OTP values are returned only outside production. Production OTP delivery requires Kavenegar SMS or TLS-enabled SMTP credentials.

Local setup:

```bash
cd backend
cp .env.example .env
# Generate independent 32-byte secrets (hex is URL-safe for the PostgreSQL DSN):
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32
# Put the three outputs into IDENTITY_POSTGRES_PASSWORD, IDENTITY_JWT_SECRET and IDENTITY_OTP_PEPPER.
# Also set ADMIN_INTERNAL_TOKEN to its own random value and configure the SMS/SMTP provider.
docker compose up --build -d
# The identity-migrate one-shot service runs before Identity/Gateway start.
# It preserves any previous SQLite-backed accounts and safely skips on a fresh install.
```

Serve the frontend on `http://localhost:8000` (for example, from the repository root with `python -m http.server 8000`). For a public site, configure `assets/js/config.js` with the public HTTPS Gateway base URL ending in `/api`, and set `GATEWAY_ALLOWED_ORIGINS` to the exact frontend origin. GitHub Pages cannot reach a developer's localhost.

## Important production qualifications

Set `ADMIN_INTERNAL_TOKEN` to a private random value of at least 32 characters before deployment. The development placeholder is rejected in production by Admin, Projects and Billing. Provider keys remain server-side; do not enter them into Admin UI.
  
Green unit/API CI tests do not prove live SMS delivery, live AI provider credentials, or production data-tier readiness. Configure Kavenegar/SMTP secrets and run the live AI provider smoke script. Redis-backed distributed throttling, object storage for artifacts, asymmetric JWT/JWKS and the Studio chat/source-editing loop remain production hardening work. The landing-page plan/approval flow, declarative Preview Engine and Studio APK-build request path are connected to their backend APIs. Identity now uses PostgreSQL; other services retain their own persistent database volumes and some still use SQLite single-instance storage.

Do not expose the development Compose stack directly to the public internet.