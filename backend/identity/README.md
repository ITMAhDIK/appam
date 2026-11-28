# Identity Service

## Implemented API
- `POST /v1/auth/signup`: create an account and issue a one-time email/mobile verification challenge.
- `POST /v1/auth/verify`: verify a challenge and return access/refresh tokens.
- `POST /v1/auth/login`: sign in verified active accounts.
- `POST /v1/auth/refresh`: atomically consume and rotate a refresh token; replay is rejected.
- `POST /v1/auth/logout`: revoke a refresh token.
- `GET /v1/auth/me`: return the authenticated user and current database roles.
- `GET /v1/users`: administrator-only paginated user listing.
- `PUT /v1/users/{user_id}/role` and `DELETE /v1/users/{user_id}/role/{role_name}`: administrator role management.
- `PATCH /v1/users/{user_id}/status`: activate/deactivate an account; an admin cannot deactivate their own account.
- `GET /health`: readiness check including database connectivity.

## Local setup
```bash
cd backend
docker compose up --build identity
```
SQLite is persisted in the `identity_data` Docker volume. For direct development:
```bash
cd backend/identity
python -m pip install -r requirements.txt
APP_ENV=development IDENTITY_DATABASE_PATH=./identity.sqlite3 uvicorn app:app --reload --port 8001
pytest -q
```

## Security controls
- Argon2id password hashing.
- Signed short-lived JWT access tokens with issuer, expiry, token type and JTI; authenticated requests also check current account active status and roles in the database.
- Opaque 384-bit refresh tokens stored only as SHA-256 digests; refresh consumption is serialized in SQLite to prevent concurrent reuse.
- OTP digests, expiry, one-time consumption and five-attempt limit; verification consumption is serialized.
- Login failure throttling per normalized contact.
- Default user role; administrator-only role and account status management.
- Self-deactivation and self-removal of admin role are blocked; unknown roles/users are rejected.
- Parameterized SQL and foreign-key constraints.

## First administrator bootstrap
After an account has registered and verified its contact, run this command from the identity service container:
```bash
python bootstrap_admin.py admin@example.com
```
The script requires console access and deliberately does not expose a public first-admin endpoint.

## Completion status and production blockers

The core local Identity API is implemented and covered by unit/API tests. It is **not yet production-complete**:
- Real SMS/email OTP delivery and resend cooldowns are not configured. Development OTP is returned only outside production; in production, users cannot complete signup until a delivery provider is connected.
- Password reset/change, MFA, device/session management, audit events and account deletion are not implemented.
- SQLite and local throttling are single-instance development adapters; migrate to PostgreSQL/Alembic and Redis before horizontal scaling.
- HS256 shared-secret validation is transitional; migrate to asymmetric signing/JWKS and revocation-aware internal identity checks.
- Gateway routing, browser session/CSRF strategy and secret-manager integration remain outstanding.
