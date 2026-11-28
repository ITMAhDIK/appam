# Orchestrator Service

## Implemented workflow

- `POST /v1/plans`: authenticate caller, verify project ownership through Project & Workspace, generate and persist an approval proposal.
- `GET /v1/plans` and `GET /v1/plans/{plan_id}`: owner-scoped plan history and details.
- `POST /v1/plans/{plan_id}/changes`: save feedback and create a revised proposal; does not write workspace files.
- `POST /v1/plans/{plan_id}/approve`: apply the proposal's files to Project & Workspace only after explicit user approval.
- `GET /health`: readiness check.

## Local run
```bash
pip install -r requirements.txt
APP_ENV=development IDENTITY_JWT_SECRET=local-development-only-change-this-secret-before-deploying PROJECTS_URL=http://localhost:8003 ORCHESTRATOR_DATABASE_PATH=./data/orchestrator.sqlite3 uvicorn app:app --reload --port 8002
```

Pass an Identity access token as `Authorization: Bearer <token>`. Orchestrator forwards this same signed token to Project & Workspace to verify project ownership and apply changes. Owner IDs are never accepted from request bodies.

## Safety and reliability

- Workspace remains unchanged while a proposal awaits approval or after a revision request.
- Approval uses a durable plan ID as the Workspace batch idempotency key.
- Project & Workspace applies all files atomically and creates one immutable snapshot.
- If the downstream call fails, the plan remains retryable in `applying` state; a retry cannot duplicate the workspace version.
- Plan records and history are owner-scoped.

## Managed AI provider and agent pipeline

The Orchestrator calls an OpenAI-compatible `/chat/completions` endpoint from the server. Configure `AI_BASE_URL`, `AI_API_KEY`, and `AI_MODEL` in the backend environment (Compose reads these from the host environment). Optional per-role overrides are `AI_MODEL_PRODUCT`, `AI_MODEL_ARCHITECT`, `AI_MODEL_UIUX`, `AI_MODEL_DEVELOPER`, `AI_MODEL_QA`, `AI_MODEL_DEBUGGER`, and `AI_MODEL_RELEASE`; each falls back to `AI_MODEL`. The default endpoint is OpenAI-compatible; providers exposing the same API contract can be used. The API key is never accepted from or returned to the browser.

The pipeline has an approval boundary: Product, Architect and UI/UX run first to prepare the proposal; Developer, QA, Debugger and Release do not run until the user explicitly approves. Outputs from planning roles are passed to execution roles as context. The execution pipeline generates the source manifest, and optional QA rejection blocks workspace writes. Developer must return a structured file manifest; paths, duplicate entries and file sizes are validated. If QA is selected, a negative QA decision stops proposal creation. The provider model and role outputs are stored with the plan and exposed in its detail response. Model selection remains server-controlled; client-supplied model names are not forwarded to the provider.

If credentials/model are missing, the API fails closed with HTTP 503. Provider outages, timeouts, authentication failures and rate limits are classified distinctly and fail without silently falling back to templates. The regression suite covers HTTP 401/403/429/5xx and timeout behavior. A real-credential smoke check is available with `python scripts/check_ai_provider.py` from the repository root; it reports only model name and success/failure, never the API key. Invalid agent output or QA rejection prevents a plan from being persisted. Revisions rerun only the planning roles and still require a fresh explicit user approval before any developer/execution agent runs. No workspace writes happen during model execution.

This phase connects real model calls, but it does not compile APKs, run Android instrumentation tests, provide live preview, or guarantee that arbitrary generated projects compile. Configure provider billing, quotas and data-processing terms before public launch.

## Live provider verification

Configure `AI_BASE_URL`, `AI_API_KEY`, and `AI_MODEL` as deployment secrets/environment values, then run `python scripts/check_ai_provider.py`. CI deliberately uses mocked provider responses; do not interpret a green unit-test run as proof of live provider connectivity. Provider quota, billing, model access and data-processing terms must be verified against the actual account.
