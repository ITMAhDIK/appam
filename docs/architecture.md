# Appam architecture

Appam is developed as independently deployable services with explicit ownership boundaries.

## Implemented service foundations

- **Identity Service:** signup, contact verification challenge, login, JWT access and rotating refresh tokens, logout, roles, admin user management and active-account controls.
- **Project & Workspace:** owns project metadata, source files and immutable snapshots; enforces owner isolation and supports idempotent atomic workspace batches.
- **Orchestrator:** persists user-owned proposals, checks project ownership through Project & Workspace, waits for explicit approval, and applies generated file batches through the workspace API.

## Remaining service boundaries

- **API Gateway:** public entry point, routing, request limits and cross-cutting policies.
- **Managed AI Agent Provider:** Orchestrator uses a server-configured OpenAI-compatible chat-completions API. Product, Architect, UI/UX, Developer, QA, Debugger and Release agents can run sequentially, sharing prior outputs. Developer file manifests are validated and optional QA rejection blocks proposal creation. Missing provider credentials fail closed; users never supply API keys.
- **Billing:** plans, orders, payments and entitlements.
- **Android Build:** isolated Gradle build jobs, artifact storage and APK delivery.

## Approval-gated project lifecycle

1. A user creates a project through Project & Workspace.
2. Orchestrator verifies project ownership using the user's Identity access token.
3. The Product, Architect and UI/UX planning roles invoke the managed model and prepare the proposal. No source files are generated and no workspace writes occur at this point.
4. The user explicitly approves the proposal.
5. Only after approval, Developer, QA, Debugger and Release roles run sequentially using the planning outputs as context. Developer output is validated and QA rejection blocks the write.
6. Orchestrator applies the complete file set through the workspace batch API.
7. Project & Workspace applies all file upserts atomically and records one immutable version. The plan ID is the idempotency key for safe retries.
8. A revision request reruns planning roles but does not modify files; a new explicit approval is required before execution roles run again.
9. Android Build will later consume a selected workspace version and produce an APK.

## Deployment constraints

Local development uses separate SQLite volumes for Identity, Projects and Orchestrator. This is persistent single-instance storage, not a horizontally scalable production data tier. SMS/email OTP delivery, gateway routing, Studio integration and APK compilation remain unimplemented. Managed AI requires server-side `AI_API_KEY` and `AI_MODEL` environment variables.
