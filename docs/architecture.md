# Appam architecture

Appam is being developed as independently deployable services with explicit ownership boundaries.

## Implemented foundations

- **Identity Service:** account lifecycle, verification challenges, password hashing, access/refresh tokens and role management.
- **Project & Workspace Service:** owns project metadata, source-file manifests/content and immutable version snapshots. It authenticates Identity access tokens and enforces owner-level isolation.

## Planned service boundaries

- **API Gateway:** public entry point, routing, request limits and cross-cutting policies.
- **Orchestrator:** proposal approval lifecycle and agent execution coordination. User approval is required before agent execution.
- **Project & Workspace:** project CRUD, editable source files, version history and restore.
- **Billing:** plans, orders, payments and entitlements.
- **Android Build:** isolated build jobs, artifact storage and APK delivery.

## Project lifecycle contract

1. A user submits an app idea.
2. Orchestrator creates a proposal; the user explicitly approves it.
3. Only after approval may agents create or modify project files.
4. Project & Workspace persists each file mutation and creates an immutable snapshot.
5. The user can reopen a project, inspect history and restore an earlier snapshot.
6. Android Build consumes a selected project version and produces a build artifact (future integration).

## Current deployment constraints

The local stack uses separate SQLite volumes for Identity and Projects. This provides persistent single-instance development storage, not a horizontally scalable production data tier. Gateway routing, Studio integration, actual agent execution and Android APK compilation are not implemented yet.
