# Integration smoke tests

## Infrastructure services

\`smoke_services.py\` verifies PostgreSQL transaction/read-write behavior, Redis TTL/read-write behavior and an S3-compatible object store's put/head/get/delete lifecycle against real service containers. These tests run in GitHub Actions using ephemeral PostgreSQL, Redis and PGSTY Silo instances.

These tests establish that the external services are reachable and support the required primitives. They do **not** migrate Identity, Projects or Orchestrator from SQLite, nor do they establish production persistence/backup/restore policies. The services remain on their current SQLite adapters until a separate migration is implemented.

## Free provider compatibility smoke tests

The \`free-provider-smoke\` CI job uses disposable local services and requires no GitHub Actions secrets or paid accounts:

- **AI:** Ollama exposes an OpenAI-compatible \`/v1/chat/completions\` endpoint. CI downloads the free \`qwen2.5:0.5b\` model and invokes Appam's actual \`ai_engine.call_model()\` adapter. The non-empty \`AI_API_KEY=ollama\` value is required by Appam configuration but is ignored by the local Ollama server. \`AI_ALLOW_INSECURE_HTTP=true\` is enabled only for this loopback integration test.
- **OTP/email:** Mailpit receives email through SMTP and exposes a local API/UI. The test runs the actual Identity FastAPI signup route, captures the OTP from Mailpit's mailbox, verifies both incorrect and correct codes, then checks login and the authenticated \`/me\` route. The generated recipient uses the reserved \`.invalid\` domain; no real email or SMS is sent.

The test adapter accepts \`SMTP_USE_TLS=false\` only outside production. Production mode continues to require SMTP TLS, and SMTP authentication is rejected unless TLS is enabled.

These tests verify Appam's provider adapters and end-to-end flow without requiring arbitrary third-party credentials. They are **not** a live test of a hosted commercial AI provider or Kavenegar/SMS carrier. Actual SMS delivery and a hosted paid/free-tier AI vendor still require credentials issued by that provider.

## Production integration boundary

PostgreSQL, Redis and S3 smoke tests prove that the service containers support the required connectivity and primitives. They do **not** prove that Appam's existing services have migrated from SQLite or that production backup/restore, retention, scaling and access-control policies are complete.
