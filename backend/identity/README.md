# Identity Service

## Implemented API
- `POST /v1/auth/signup`: create account and issue a one-time verification challenge.
- `POST /v1/auth/verify`: verify email/mobile challenge and return an access/refresh token pair.
- `POST /v1/auth/login`: sign in verified active accounts.
- `POST /v1/auth/refresh`: rotate refresh token; old token is immediately revoked.
- `POST /v1/auth/logout`: revoke the supplied refresh token.
- `GET /v1/auth/me`: return authenticated identity and roles.
- `GET /v1/users`: administrator-only paginated user listing.
- `PUT /v1/users/{user_id}/role` and `DELETE /v1/users/{user_id}/role/{role_name}`: administrator role management.
- `GET /health`: readiness check including database connectivity.

## Local setup
```bash
cd backend
docker compose up --build identity
```
The local SQLite database is persisted in the `identity_data` Docker volume. For direct Python development:
```bash
cd backend/identity
python -m pip install -r requirements.txt
APP_ENV=development IDENTITY_DATABASE_PATH=./identity.sqlite3 uvicorn app:app --reload --port 8001
pytest -q
```

In non-production environments, signup responses include `development_verification_code` to make the flow testable without an SMS/email provider. This field is **never returned in production**. Production delivery requires a configured SMS/email adapter; until then users cannot receive OTPs and signup is not production-ready.

## Security controls
- Argon2id password hashing through pwdlib.
- Short-lived signed JWT access tokens with issuer, expiry, token type and JTI claims.
- Opaque 384-bit refresh tokens stored only as SHA-256 digests, with single-use rotation and revocation.
- OTP hashes, expiry, one-time use and five-attempt limit.
- Login failure throttling per normalized contact.
- Default user role on signup; admin assignment restricted to administrators.
- User active-state check on authenticated requests.
- Parameterized SQL and foreign-key constraints.

## First administrator bootstrap\n\nAfter a user has registered and verified their contact, run this command from the identity service container:\n\n\\`\\`\\`bash\npython bootstrap_admin.py admin@example.com\n\\`\\`\\`\n\nThe script requires console access to the service and deliberately does not expose a public first-admin endpoint.\n\n## Production blockers / next hardening
- Replace SQLite with PostgreSQL and use Alembic migrations before horizontal scaling.
- Configure real SMS/email delivery, resend cooldowns, provider callbacks and delivery observability.
- Move login throttling to Redis for multi-replica consistency and add IP/device-level throttles at the gateway.
- Add CSRF protections if refresh tokens are moved to secure cookies; keep browser tokens out of localStorage in production.
- Add password reset, MFA, session/device management, audit events, key rotation and JWKS/public-key validation.
- Configure a secret manager and a dedicated JWT signing key. Production startup intentionally fails without a 32-character secret.
- Add gateway integration so other services receive verified identity context; do not trust client-supplied role headers.
