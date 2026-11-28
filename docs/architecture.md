# Appam architecture

Appam is developed as independently deployable services with explicit ownership boundaries.

## Implemented service foundations

- **Identity Service:** signup, OTP delivery adapters, verification resend, password recovery, Argon2id passwords, JWT access and rotating refresh tokens, logout, roles and administrator controls.
- **Project & Workspace:** owns project metadata, source files and immutable snapshots; enforces owner isolation and supports idempotent atomic workspace batches.
- **Orchestrator:** persists user-owned proposals, checks project ownership through Project & Workspace, waits for explicit approval and applies generated file batches through the workspace API.
- **Android Build:** retrieves an owner-authorized immutable workspace version, schedules an isolated Gradle Job, tracks job status/logs and delivers a checksum-verified debug APK.

## Remaining service boundaries

- **API Gateway:** public entry point, authenticated routing, request limits and cross-cutting policies.
- **Managed AI Agent Provider:** Orchestrator uses a server-configured OpenAI-compatible chat-completions API. Product, Architect, UI/UX, Developer, QA, Debugger and Release agents run sequentially with approval gating. Provider credentials remain server-side.
- **Billing:** plans, orders, payments and entitlements.

## Approval-gated project lifecycle

1. A user creates a project through Project & Workspace.
2. Orchestrator verifies project ownership using the user's Identity access token.
3. Product, Architect and UI/UX prepare a proposal without writing source files.
4. The user explicitly approves the proposal.
5. Developer, QA, Debugger and Release run after approval; Developer output is validated and QA rejection blocks the write.
6. Orchestrator applies the file set through the workspace batch API.
7. Project & Workspace applies all file upserts atomically and records one immutable version.
8. Android Build receives the project and selected version IDs, forwards the caller's authorization to Project & Workspace, and fetches that exact immutable snapshot.
9. The API writes the source into a per-build directory on a shared ReadWriteMany PVC and creates a short-lived Kubernetes Job.
10. The Job runs Gradle in a non-root, resource-limited worker with no service-account token and no access to other build directories.
11. The worker creates and validates a debug APK, writes the artifact and SHA-256 metadata to the build directory, then exits.
12. Android Build updates the durable build record and serves the APK only to the owning user.

## Deployment constraints

Identity, Projects, Orchestrator and Android Build still use SQLite single-instance adapters. Android Build therefore runs one controller replica with a ReadWriteMany volume shared with ephemeral Jobs. Horizontal scaling requires PostgreSQL/Alembic and object storage for artifacts. Build pods need outbound HTTPS for Gradle dependency resolution; production must enforce an egress allowlist or internal artifact mirror.

The Android worker receives no application secrets or signing keys. Only debug APK builds are enabled; release signing requires a dedicated audited signing service. Live provider credentials, production data services, gateway routing and Studio integration remain outstanding.