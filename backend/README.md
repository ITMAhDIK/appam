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

The built-in agent adapter currently generates a deterministic Android Kotlin starter (Gradle settings, app module, manifest, MainActivity and README). It proves the approval and workspace integration path, but it is **not a managed LLM** and does not implement all selected agent roles yet. No provider API key is required from users; managed AI provider integration is a future server-side adapter. APK compilation is not performed by this service.

Project & Workspace and Orchestrator validate Identity-issued access JWTs using the shared `IDENTITY_JWT_SECRET`, issuer `appam-identity`, and access-token type. This HS256 shared-secret arrangement is transitional; use asymmetric signing/JWKS and revocation-aware identity checks before multi-service production deployment.

Compose persists Identity, Projects and Orchestrator data in separate Docker volumes. Real SMS/email OTP delivery is not connected. Gateway routing and Studio frontend integration are not yet implemented; APIs are reachable directly on their local service ports.

SQLite is a single-instance development adapter. Before horizontal scaling, migrate metadata to PostgreSQL with Alembic migrations, use Redis for rate limiting/coordination, and move larger source blobs/snapshots to durable object storage. Do not expose this development stack directly to the public internet.
