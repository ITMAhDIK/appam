# Appam architecture

## Product flow
1. A user submits a Persian natural-language idea.
2. API Gateway authenticates the user and creates a project conversation.
3. AI Orchestrator calls the selected planning model through server-side provider adapters. The result is a structured specification: goals, personas, screens, workflows, data entities, integrations, constraints, acceptance criteria, and risks.
4. Agent Planner selects Product, Architect, UI/UX, Developer, QA, Debugger, and Release agents automatically. Users may override the selection.
5. The proposal is shown to the user. Execution is blocked until explicit approval. "Needs changes" returns to planning with the requested edits.
6. After approval, the workflow engine schedules bounded tasks. Agents operate on a versioned workspace and submit reviewable changes through controlled tools.
7. Android Build Service runs Gradle in an isolated worker, produces an APK, executes tests, and stores artifacts.
8. The user previews the build, requests changes, downloads the APK, and exports the editable source project.

## Microservice boundaries

| Service | Responsibility | Data ownership |
|---|---|---|
| Identity | signup, login, sessions, roles | users, credentials, sessions |
| API Gateway | routing, rate limits, request IDs | gateway config |
| Project | projects, versions, source manifests | project metadata |
| AI Orchestrator | model routing, prompt planning, agent workflows | runs, tasks, approvals |
| Model Provider | provider adapters, quotas, cost tracking | provider config, usage |
| Workspace | files, diffs, snapshots | workspace metadata |
| Preview | preview sessions and emulator bridge | preview sessions |
| Android Build | isolated Gradle builds, APK artifacts | build jobs, artifacts |
| Billing | plans, invoices, payments, entitlements | billing records |
| Notification | SMS/email/in-app events | delivery state |
| Admin & Analytics | feature flags, pricing, usage metrics | operational config |

Services own their data and communicate through versioned HTTP APIs and asynchronous events. No service should query another service's database directly.

## Agent workflow
- Product Agent: requirements and acceptance criteria.
- Architect Agent: Kotlin/Android architecture, persistence, APIs, and dependencies.
- UI/UX Agent: navigation, screen specifications, design tokens, accessibility.
- Developer Agent: small, reviewable implementation tasks.
- QA Agent: unit, integration, and UI tests.
- Debugger Agent: reproducible diagnosis and bounded patches.
- Release Agent: release criteria and signed build request.

The orchestrator coordinates work; it is not a monolithic model. It selects the user's chosen planning model and delegates through provider adapters. Agent prompts and outputs are structured and versioned.

## Approval state machine
`DRAFT → PLANNING → AWAITING_APPROVAL → APPROVED → QUEUED → RUNNING → TESTING → BUILDING → READY`

Alternative transitions:
- `AWAITING_APPROVAL → REVISION_REQUESTED → PLANNING`
- Execution may transition to `FAILED` with recoverable diagnostics.
- A user can cancel a run; workers must stop and clean up.

Only an explicit approval action can move a project from `AWAITING_APPROVAL` to `APPROVED`.

## Production requirements
- PostgreSQL per service boundary, Redis for ephemeral coordination, object storage for source snapshots and APKs.
- RabbitMQ or NATS for long-running agent and build jobs.
- Secrets manager; never return provider API keys to the browser.
- Disposable build workers with restricted egress, resource quotas, timeouts, and no privileged mode.
- APK signing in a dedicated boundary. Keep signing keys outside worker images.
- Audit logs for approvals, source edits, payments, and admin actions.
- Idempotency keys for payment and build requests.
- Per-user quotas and transparent cost estimates before expensive operations.

## GitHub Pages limitation
GitHub Pages serves static assets only. It cannot host the API gateway, databases, model calls, emulator preview, or Gradle workers. Deploy the frontend to Pages and backend services to separate infrastructure.
