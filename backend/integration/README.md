# Integration smoke tests

`smoke_services.py` verifies PostgreSQL transaction/read-write behavior, Redis TTL/read-write behavior and an S3-compatible object store's put/head/get/delete lifecycle against real service containers. These tests are executed in GitHub Actions using ephemeral PostgreSQL, Redis and PGSTY Silo instances.

These tests establish that the external services are reachable and support the required primitives. They do **not** migrate Identity, Projects or Orchestrator from SQLite, nor do they establish production persistence/backup/restore policies. The services remain on their current SQLite adapters until a separate migration is implemented.

`smoke_otp_providers.py` validates Kavenegar account credentials using the Account Info API and validates SMTP TLS/authentication. An actual OTP/email is sent only when `APPAM_OTP_TEST_PHONE` or `APPAM_OTP_TEST_EMAIL` is configured as an explicit test destination. No destination means no message is sent.

The external provider CI job reads credentials from GitHub Actions Secrets. Configure:

- `AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL`
- `KAVENEGAR_API_KEY`, optionally `KAVENEGAR_OTP_TEMPLATE`, `APPAM_OTP_TEST_PHONE`
- `SMTP_HOST`, optionally `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `APPAM_OTP_TEST_EMAIL`

An empty/missing credential produces an explicit **skipped** check, not a passed live-integration test. The AI smoke request is a real provider API call and may be billable. SMS/email delivery tests can send one test message to the explicitly configured destination.
The ephemeral CI object-store image uses [PGSTY Silo](https://github.com/pgsty/silo), a maintained MinIO-compatible S3 server. MinIO's upstream repository was archived in April 2026, so the CI job does not depend on the discontinued upstream image. 
