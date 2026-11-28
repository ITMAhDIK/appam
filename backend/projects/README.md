# Project & Workspace Service

FastAPI service that owns Appam project metadata, source files and immutable workspace snapshots.

## Local run
```bash
pip install -r requirements.txt
PROJECTS_DATABASE_PATH=./data/projects.sqlite3 IDENTITY_JWT_SECRET=local-development-only-change-this-secret-before-deploying uvicorn app:app --reload --port 8003
```

In Docker Compose, the service is available at `http://localhost:8003`. Send an Identity access token in `Authorization: Bearer <access_token>`.

## API

- `POST /v1/projects` — create a project and its initial empty version.
- `GET /v1/projects` — list only the caller's projects (paginated).
- `GET /v1/projects/{project_id}`, `PATCH`, `DELETE` — project lifecycle.
- `GET /v1/projects/{project_id}/files` — file manifest.
- `PUT /v1/projects/{project_id}/files/{path}` — create/update a source file; each successful mutation creates a version.
- `GET /v1/projects/{project_id}/files/{path}`, `DELETE` — read/delete a file.
- `POST /v1/projects/{project_id}/versions` — manual checkpoint.
- `GET /v1/projects/{project_id}/versions` — immutable version history.
- `GET /v1/projects/{project_id}/versions/{version_id}` — inspect a full snapshot.
- `POST /v1/projects/{project_id}/versions/{version_id}/restore` — restore a snapshot as a new version (history is never rewritten).

## Data and security

- Every query is scoped by the authenticated JWT subject; inaccessible and non-existent project IDs both return 404.
- JWT signature, issuer, expiry and `type=access` are validated. The secret must match Identity's secret.
- Workspace paths are relative POSIX paths. Absolute paths, traversal segments, empty segments, backslashes, control characters and excessive depth are rejected.
- Defaults: 1 MiB per UTF-8 file, 10 MiB serialized snapshot, 500 files/project, 100 items/page.
- Files and snapshots are stored transactionally in SQLite for local/single-instance development. File writes, deletes and restores produce immutable snapshots.

## Production work still required

This service is functional for local integration and automated tests, not production-scalable yet. Replace SQLite with PostgreSQL and migrations; store large source blobs in object storage; use asymmetric Identity signing/JWKS and revocation-aware identity checks; add audit events, quotas/retention and malware scanning; route through the API Gateway; and wire Studio's file tree/editor to these endpoints. No APK compilation is performed here.
