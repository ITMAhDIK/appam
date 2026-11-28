# Appam architecture

Appam uses independently deployable FastAPI services with explicit data and ownership boundaries. The current branch is a service-separated microservice architecture with a single public API Gateway. It is not yet a fully horizontally scalable production platform because several service-owned databases still use SQLite.

## Service boundaries

- **API Gateway:** the only public backend entry point. It applies an explicit route/method allowlist, request-size limits and frontend-origin CORS policy, then forwards the caller's authorization to internal services.
- **Identity:** signup, mobile/email OTP, login, recovery, Argon2id password hashes, roles, access tokens and rotating refresh sessions. Owns PostgreSQL 16 in deployment.
- **Project & Workspace:** owns project metadata, source files and immutable versions; enforces per-user ownership and atomic idempotent workspace batches.
- **Orchestrator:** verifies project ownership, runs approval-gated AI agents, persists owner-scoped plans and applies generated file batches through Projects.
- **Android Build:** retrieves an owner-authorized immutable version, schedules an isolated Kubernetes Gradle Job, tracks logs/status and serves checksum-verified debug APKs.
- **Preview Engine:** creates owner-scoped declarative preview sessions from immutable workspace versions and streams updates over authenticated SSE. It is not a native Android emulator.
- **Billing:** owns plans, orders, payments, wallet ledger and subscription entitlements.
- **Admin:** owns operator controls, model routing, pricing configuration, usage metering and audit records. Its internal endpoints are not publicly routed.

## Data ownership and deployment state

Identity uses PostgreSQL 16 and a one-shot Compose migration service that initializes the PostgreSQL schema and migrates the previous Identity SQLite volume before the Identity API starts. The legacy volume remains read-only during migration.

Projects, Orchestrator, Android Build, Preview, Billing and Admin each have their own database file and persistent Docker volume in the current deployment. These are distinct service-owned stores, not one shared database. Several still use SQLite WAL, so each such service currently needs a single writer/controller instance. Horizontal scaling requires a managed PostgreSQL migration for those services and object storage for build artifacts.

Only the Gateway publishes a host port in the Compose stack. The database and service ports remain private on the Docker network.

## Authenticated product lifecycle

1. A visitor signs up with email or Iranian mobile, receives a one-time OTP and verifies contact ownership through the Identity service.
2. Identity stores the user, role and hashed credentials in PostgreSQL, then returns a short-lived access token and opaque rotating refresh token.
3. The browser stores the session in sessionStorage and calls service APIs only through the Gateway; it never receives database credentials or AI provider secrets.
4. The user creates a project through Projects. Orchestrator validates ownership by forwarding the user's access token to Projects.
5. Product, Architect and UI/UX agents prepare a proposal. No source files are applied at this stage.
6. The user explicitly approves. Developer and QA then run; invalid output or QA rejection prevents the workspace write.
7. Orchestrator applies the generated file set using a stable idempotency key. Projects writes the files atomically and creates an immutable workspace version.
8. Studio opens the Preview Engine for the owned project and can submit a build request for the selected immutable version.
9. Android Build fetches that exact version with the caller's authorization, validates paths and limits, then schedules a restricted non-root Kubernetes Job.
10. The worker produces a debug APK. Android Build verifies its digest and exposes status, logs and download only to the owning user.

## Security boundaries

- Identity, Orchestrator, Projects, Preview, Billing, Build and Admin validate the caller or internal service credential at their own boundary.
- Provider API keys and SMS/email secrets are server-side only.
- Generated source is untrusted input. Build execution is isolated in ephemeral Kubernetes Jobs with resource limits, no service-account token and no application secrets.
- Internal Admin metering/model endpoints are not allowlisted through the public Gateway.
- Production requires distinct high-entropy JWT, OTP-pepper, database and internal-service secrets plus an exact HTTPS Gateway CORS origin.

## Explicit remaining limitations

The Studio chat and tree are not yet a full source editor or iterative AI editing loop. The Save button creates a workspace checkpoint rather than editing files. The Preview Engine is a declarative representation rather than a native Android runtime. Current APK packaging is debug-only; release signing needs a managed signing service. Billing requires live merchant credentials and production callback configuration. Redis-backed distributed throttling, object storage, asymmetric JWT/JWKS, and PostgreSQL migrations for the SQLite-backed services remain hardening work.
