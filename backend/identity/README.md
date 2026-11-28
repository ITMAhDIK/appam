# Identity Service

## Implemented API
- `POST /v1/auth/signup`: create an account and issue a one-time email/mobile verification challenge.
- `POST /v1/auth/verify`: verify a challenge and return access/refresh tokens.
- `POST /v1/auth/verification/resend`: request a fresh signup code with a per-account cooldown.
- `POST /v1/auth/password-reset/request`: request a reset code without revealing whether an account exists.
- `POST /v1/auth/password-reset/confirm`: consume a one-time reset code, update the Argon2id password hash and revoke all refresh sessions.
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
docker compose up --build -d identity
# Run once when upgrading from a previous SQLite-backed deployment:
docker compose exec identity python migrate_sqlite_to_postgres.py
```
The Docker Compose stack provisions a dedicated PostgreSQL 16 database in the persistent `identity_db_data` volume. Identity uses PostgreSQL whenever `IDENTITY_DATABASE_URL` is configured. SQLite is retained only as a local/unit-test adapter. The previous `identity_data` volume is mounted read-only at `/legacy-data` so existing accounts can be migrated before opening registration to users. For direct development:
```bash
cd backend/identity
python -m pip install -r requirements.txt
APP_ENV=development IDENTITY_DATABASE_PATH=./identity.sqlite3 uvicorn app:app --reload --port 8001
pytest -q
```

## Legacy SQLite migration

When upgrading from an earlier Compose release, run `docker compose exec identity python migrate_sqlite_to_postgres.py` after PostgreSQL is healthy and before allowing new registrations. The script is idempotent, refuses to merge into a non-empty user table, maps roles by name, and migrates password hashes, verified contacts, OTP/reset challenges and refresh-session records in one PostgreSQL transaction. If no old SQLite file exists, it reports a safe skip. Keep the old Docker volume and a backup until the migration has been verified.

## Security controls
- Argon2id password hashing.
- Signed short-lived JWT access tokens with issuer, expiry, token type and JTI; authenticated requests also check current account active status and roles in the database.
- Opaque 384-bit refresh tokens stored only as SHA-256 digests; refresh consumption is serialized with PostgreSQL row locks (or an immediate SQLite transaction) to prevent concurrent reuse.
- OTP digests use server-side HMAC pepper, expiry, one-time consumption and five-attempt limit; verification consumption is serialized with database locks.
- Kavenegar SMS and SMTP email delivery adapters use server-side environment secrets; production fails closed if the selected delivery channel is not configured.
- Password reset uses an enumeration-safe request response, resend cooldown, five-attempt limit, HMAC-protected challenge, one-time consumption and refresh-session revocation.
- PostgreSQL 16 stores accounts, roles, OTP challenges, password resets, login attempts and refresh sessions in deployment. SQLite uses WAL/FULL durability only in local/unit-test mode.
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
- Configure `KAVENEGAR_API_KEY` (and optionally `KAVENEGAR_OTP_TEMPLATE`) for SMS, or `SMTP_HOST`, `SMTP_FROM`, and optional SMTP credentials for email. The adapter and failure paths are tested, but a live delivery has not been validated until real deployment credentials are supplied.
- Redis-backed distributed throttling remains outstanding; current per-account login and OTP controls are persisted in PostgreSQL.
- Password reset/change, MFA, device/session management, audit events and account deletion are not implemented.
- Redis-backed distributed rate limiting and asymmetric JWT/JWKS remain hardening work for high-traffic/horizontally scaled deployments.
- HS256 shared-secret validation is transitional; migrate to asymmetric signing/JWKS and revocation-aware internal identity checks.
- Configure the public Gateway URL in `assets/js/config.js` and set `GATEWAY_ALLOWED_ORIGINS` to the exact HTTPS frontend origin before deployment. Never commit provider credentials.

## OTP configuration

Set `IDENTITY_OTP_PEPPER` to an independent random secret. For SMS, set `KAVENEGAR_API_KEY`; optionally set `KAVENEGAR_OTP_TEMPLATE` for the Verify Lookup endpoint. For email, set `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, and optionally `SMTP_USERNAME` / `SMTP_PASSWORD`. Never commit these values. Password reset is available through the two `/v1/auth/password-reset/*` endpoints.
