# Backend services

Independently deployable FastAPI services. Identity and Project & Workspace are implemented with tested SQLite development adapters; Orchestrator, Billing, Android Build and Gateway remain scaffolds.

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

- **Identity:** signup, contact verification challenge, login, JWT access tokens, rotating refresh tokens, logout, roles, admin user management, Argon2id password hashing, rate limiting and tests. See `identity/README.md`.
- **Project & Workspace:** authenticated project CRUD, owner isolation, workspace file CRUD, path validation, size/file-count limits, automatic immutable snapshots, version history and restore. See `projects/README.md`.
- **Gateway, Orchestrator, Billing, Android Build:** initial scaffolds; production routing and business logic remain to be implemented.

Project & Workspace validates Identity-issued access JWTs using the shared `IDENTITY_JWT_SECRET`, issuer `appam-identity`, and access-token type. Access tokens are short-lived (15 minutes by default); disabling an account does not revoke an already-issued access JWT until it expires. The shared-secret HS256 arrangement is a transitional internal-service contract; move to asymmetric signing/JWKS before multi-service production deployment.

Compose persists Identity and Projects data in separate Docker volumes. Set a strong `IDENTITY_JWT_SECRET` and `APP_ENV=production` for production. Real SMS/email OTP delivery is not connected. Gateway routing and frontend integration are not yet implemented, so use the service's direct local port (8003) for API testing.

SQLite is a single-instance development adapter. Before horizontal scaling, migrate metadata to PostgreSQL with migrations and move larger source-file blobs/snapshots to durable object storage. Do not expose this development stack directly to the public internet.
