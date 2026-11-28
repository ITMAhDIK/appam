# Backend services

Independently deployable FastAPI services. Identity, Project & Workspace, and the approval-gated Orchestrator have tested local implementations. Gateway routing, managed LLM execution, Billing, and Android APK builds remain separate integration phases.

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

## Service status

- **Identity:** signup, contact verification challenge, login, JWT access tokens, rotating refresh tokens, logout, roles, admin user listing, role assignment/removal, account activation/deactivation, Argon2id password hashing, rate limiting and tests. See `identity/README.md`.
- **Project & Workspace:** authenticated project CRUD, owner isolation, workspace file CRUD, path validation, size/file-count limits, automatic immutable snapshots, version history, restore, and atomic idempotent batch writes for agent output. See `projects/README.md`.
- **Orchestrator:** authenticated plan creation against an owned project, persisted proposals, explicit approval gate, revision requests, owner-scoped plan history, and idempotent application to Project & Workspace. See `orchestrator/README.md`.
- **Gateway, Billing, Android Build:** scaffolds; public routing, commerce and real APK compilation remain to be implemented.

Orchestrator forwards the user's signed Identity access token to Project & Workspace. It does not accept client-supplied owner IDs. Plans cannot mutate workspace files until explicit approval. A durable plan ID is also used as the workspace batch idempotency key, so retries after partial network failures do not create duplicate versions.

**Managed AI:** Orchestrator now calls a server-configured OpenAI-compatible chat-completions provider. Set `AI_BASE_URL`, `AI_API_KEY`, and `AI_MODEL` in the backend environment; Compose passes them only to the Orchestrator. Optional `AI_MODEL_PRODUCT`, `AI_MODEL_ARCHITECT`, `AI_MODEL_UIUX`, `AI_MODEL_DEVELOPER`, `AI_MODEL_QA`, `AI_MODEL_DEBUGGER`, and `AI_MODEL_RELEASE` variables override the default model per agent role. Users never submit provider credentials. Product, Architect and UI/UX first prepare a proposal. Only after explicit user approval do Developer, QA, Debugger and Release run; prior planning outputs are passed as context. QA rejection prevents workspace writes. The Developer Agent returns a validated file manifest, and QA rejection blocks proposal persistence. Missing credentials fail closed with HTTP 503; there is no silent deterministic fallback. Provider/model configuration and agent outputs are stored with each plan.

The model integration generates source files but does not compile APKs, execute Android tests or provide live preview. Generated projects still require the separate Android Build phase and build verification.

Project & Workspace and Orchestrator validate Identity-issued access JWTs using the shared `IDENTITY_JWT_SECRET`, issuer `appam-identity`, and access-token type. This HS256 shared-secret arrangement is transitional; use asymmetric signing/JWKS and revocation-aware identity checks before multi-service production deployment.

Compose persists Identity, Projects and Orchestrator data in separate Docker volumes. Real SMS/email OTP delivery is not connected. Gateway routing and Studio frontend integration are not yet implemented; APIs are reachable directly on their local service ports.

SQLite is a single-instance development adapter. Before horizontal scaling, migrate metadata to PostgreSQL with Alembic migrations, use Redis for rate limiting/coordination, and move larger source blobs/snapshots to durable object storage. Do not expose this development stack directly to the public internet.
