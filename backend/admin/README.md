# Admin Service

Operator control plane for Appam platform services.

## Capabilities
- Fresh administrator authorization through Identity \`/v1/auth/me\` on every human-facing request.
- User listing, role assignment/removal and account activation/deactivation proxied to Identity.
- Model registry and per-agent model routing. Provider API keys and base URLs remain server-side secrets.
- Subscription price management proxied to Billing using integer Rial. Existing paid orders keep their original amount snapshot.
- API usage records with provider-reported token counts where available, estimates otherwise, user/project/agent/model breakdown and configurable provider cost rates.
- Administrative audit log and cross-user project listing through a narrowly scoped internal Projects API.

## Run
\`\`\`bash
cd backend
docker compose up --build admin
\`\`\`
The Admin API is available through Gateway at `/api/admin/*`. Open `admin.html` and sign in through the normal Appam Identity login using an account with the `admin` role. The page restores the shared Identity session (including refresh-token rotation), checks the current user with Identity, and verifies the Admin API connection through Gateway before showing the dashboard. Do not paste or separately store access tokens in the Admin page.
Every Admin API request independently calls Identity `/v1/auth/me` with the forwarded Bearer token and checks the user's current `admin` role. Authorization is based on Identity's database, not stale browser state or a JWT role claim. Missing/expired tokens receive `401`; authenticated users without the role receive `403`.

## Internal security
Set a random `ADMIN_INTERNAL_TOKEN` (at least 32 characters in production). It is shared only by Admin, Billing, Projects and Orchestrator containers and never exposed to the browser. The Admin service uses this separate service-to-service credential when calling protected internal Projects and Billing APIs.

## Model management and metering
Each agent role (including \`default\`) can be mapped to a model. Orchestrator asks Admin for the active model; provider API credentials remain in its environment. Standard provider token usage is stored as provider data; if not returned, Appam stores transparent approximate token estimates. Cost is integer micro-USD from the configured USD-per-million-token prices. These values estimate provider spend; they are not customer invoices or Rial charges.

## Operational limits
Admin uses SQLite WAL for single-node operation. PostgreSQL migration, durable event outbox, granular RBAC, SSO/MFA and immutable external audit storage remain production-hardening tasks.
