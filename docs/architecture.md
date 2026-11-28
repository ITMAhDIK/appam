# Appam architecture

Appam is developed as independently deployable services with explicit ownership boundaries.

## Implemented service foundations

- **Identity Service:** signup, contact verification challenge, login, JWT access and rotating refresh tokens, logout, roles, admin user management and active-account controls.
- **Project & Workspace:** owns project metadata, source files and immutable snapshots; enforces owner isolation and supports idempotent atomic workspace batches.
- **Orchestrator:** persists user-owned proposals, checks project ownership through Project & Workspace, waits for explicit approval, and applies generated file batches through the workspace API.

## Remaining service boundaries

- **API Gateway:** public entry point, routing, request limits and cross-cutting policies.
- **Managed AI Agent Provider:** server-side model selection and agent orchestration. The current built-in template agent is deterministic and is not a connected LLM.
- **Billing:** plans, orders, payments and entitlements.
- **Android Build:** isolated Gradle build jobs, artifact storage and APK delivery.

## Approval-gated project lifecycle

1. A user creates a project through Project & Workspace.
2. Orchestrator verifies project ownership using the user's Identity access token.
3. Orchestrator creates and persists a proposal plus generated file manifest. No workspace writes occur at this point.
4. The user explicitly approves the proposal.
5. Orchestrator applies the complete file set through the workspace batch API.
6. Project & Workspace applies all file upserts atomically and records one immutable version. The plan ID is the idempotency key for safe retries.
7. A revision request regenerates a proposal but does not modify files; a new explicit approval is required.
8. Android Build will later consume a selected workspace version and produce an APK.

## Deployment constraints

Local development uses separate SQLite volumes for Identity, Projects and Orchestrator. This is persistent single-instance storage, not a horizontally scalable production data tier. SMS/email OTP delivery, gateway routing, managed LLM provider, Studio integration and APK compilation remain unimplemented.
