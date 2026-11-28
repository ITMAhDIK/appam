# Appam Billing Service

Billing owns Rial payment intents, subscription plans, subscription entitlements, wallet balances and an append-only wallet transaction ledger. Identity owns authentication; Billing trusts only a signed Identity access JWT and always derives the owner from its \`sub\` claim.

## Prices and currency

Previously published prices:
- Pro monthly: 899,000 Toman = **8,990,000 Rial**
- Pro quarterly: 2,499,000 Toman = **24,990,000 Rial**

Amounts stored and sent to the PSP are integer Rial. API responses include display-only Toman conversion. The client cannot submit or override subscription prices.

## Zarinpal v4

Configure server-side:
- \`BILLING_ZARINPAL_MERCHANT_ID\`
- \`BILLING_ZARINPAL_SANDBOX=true\` for test mode; false for production
- \`BILLING_CALLBACK_URL\`: public callback URL routed through the Gateway
- \`BILLING_DATABASE_PATH\`: persistent SQLite path for local development

The adapter calls the v4 request and verify JSON endpoints. It creates a payment authority and StartPay URL. A subscription is activated or wallet is credited only after server-to-server verification with the original Rial amount. Codes 100 and 101 are handled idempotently. A browser redirect alone never grants an entitlement.

Reference: [Zarinpal v4 official sample repository](https://github.com/ZarinPal-Lab/Zarinpal-RestAPI-Sample-php/blob/master/Request.php).

## API

- \`GET /v1/plans\`
- \`POST /v1/checkout\` with \`plan_id\` and \`idempotency_key\`
- \`GET /v1/payments/{order_id}\` (owner scoped)
- \`GET /v1/payments/zarinpal/callback?Authority=...&Status=...\` (provider callback)
- \`GET /v1/subscriptions/me\`
- \`POST /v1/wallet/topups\` with Rial amount and idempotency key
- \`GET /v1/wallet\`
- \`GET /v1/wallet/transactions\`
- \`POST /v1/wallet/checkout\` to buy a subscription using the wallet

## Wallet ledger

Balances are integer Rial. A balance update and immutable ledger entry are inserted in the same DB transaction. Gateway top-ups are credited only after successful provider verification. Wallet subscription purchases debit the exact server-side plan price. Insufficient balance is rejected atomically. Clients cannot directly modify a balance. Unique payment references and idempotency keys prevent duplicate callbacks or replayed wallet purchases from double-crediting/debiting.

## Local run

\`\`\`bash
pip install -r requirements.txt
APP_ENV=development IDENTITY_JWT_SECRET=local-development-only-change-this-secret-before-deploying BILLING_ZARINPAL_MERCHANT_ID=your-sandbox-merchant BILLING_ZARINPAL_SANDBOX=true BILLING_CALLBACK_URL=http://localhost:8080/api/billing/v1/payments/zarinpal/callback BILLING_DATABASE_PATH=./data/billing.sqlite3 uvicorn app:app --reload --port 8004
\`\`\`

Never put merchant credentials in the browser or commit them. The landing-page login is backed by the Identity service through the API Gateway. The Billing page calls `AppamAuth.restoreSession()` before showing account data; this validates `GET /identity/v1/auth/me`, refreshes an expired access token using the rotating refresh token, and then sends the current signed Identity access JWT in the `Authorization: Bearer` header through `/api/billing/*`. Billing never accepts a demo token or client-supplied owner ID. If authentication is missing or invalid, the user is sent back to the Identity login and returned to the same Billing URL after login.

For production, configure `APPAM_API_BASE` to the public HTTPS Gateway URL ending in `/api` and include the exact frontend origin in Gateway `GATEWAY_ALLOWED_ORIGINS`. The Gateway must be able to resolve the private Billing Service address configured by `BILLING_URL`; the Billing Service and Identity must use the same `IDENTITY_JWT_SECRET`. The CI suite includes a signed-JWT request routed through the Gateway into the real Billing FastAPI application and verifies missing/expired tokens are rejected.

## Production boundary

The provider adapter and callback flow are tested with deterministic fixtures. No live merchant credential or production payment was provided or exercised. Refunds, automatic renewal, invoices/tax, withdrawals, chargeback webhooks, production reconciliation, and financial audit trails remain unimplemented. SQLite WAL is a single-instance development adapter; production scaling requires PostgreSQL migrations and transactional constraints, secret management, HTTPS callbacks, provider egress restrictions and operational reconciliation. Obtain finance/legal approval before accepting real customer payments.
