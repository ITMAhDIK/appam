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

## Current agent limitation

The built-in Developer Agent generates a deterministic Android Kotlin starter project. The proposal lists requested agent roles, but no external managed LLM provider is connected yet. Users do not provide API keys. A server-side managed provider adapter and full Product/Architect/UI/QA agent execution remain future work. This service does not compile APKs.
