# Backend services

Independently deployable FastAPI service scaffolding. Identity is the first implemented service; the remaining service directories are API-contract placeholders.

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

- **Identity:** signup, contact verification challenge, login, JWT access tokens, rotating refresh tokens, logout, user roles, admin-only user management, SQLite persistence, Argon2id password hashing, rate limiting and automated tests. Read `identity/README.md`.
- **Gateway, Orchestrator, Projects, Billing, Android Build:** initial scaffolds; production routing and business logic remain to be implemented.

The local Compose configuration persists Identity data in a Docker volume. Set a strong `IDENTITY_JWT_SECRET` and `APP_ENV=production` for a production deployment. Real SMS/email OTP delivery is not yet connected, so the local development verification code is not a production delivery mechanism.

Do not expose this development stack directly to the public internet. SQLite is a single-instance development adapter; use PostgreSQL and Redis before horizontal scaling.
