# Appam

**AI-powered app builder focused on Android (Kotlin), designed for non-technical users in Iran.**

Appam turns a natural-language idea into an approved product plan, then coordinates specialized AI agents to build, test, preview, and package an Android application.

## Product principles

- Persian-first, RTL-first experience.
- Users do not need API keys. Appam-managed model access is the default; BYOK is an advanced optional mode.
- The user reviews and approves the generated plan before execution.
- Agent selection is automatic by default, with manual overrides planned.
- Kotlin is the first Android target.
- Users receive an installable APK and retain an editable source project.
- Frontend is hosted on GitHub Pages; backend services and build workers run on separate infrastructure.

## Current status

This branch contains a working microservice foundation and an integrated browser-to-backend workflow. It is not yet a production deployment: public infrastructure, provider credentials, and several product capabilities still need configuration or implementation.

**Working application flow in this branch**
- Signup with email or Iranian mobile number, OTP verification/resend, login, logout, password recovery, refresh-token rotation and PostgreSQL-backed user/role/session storage.
- Project creation with owner isolation and persistent Project & Workspace storage.
- Real Orchestrator calls through the Gateway. Product, Architect and UI/UX agents create an approval proposal; after the user approves, Developer and QA execute and generated files are committed as an immutable workspace version.
- Studio connects to the declarative Preview Engine and can request a real debug APK build through the Android Build API, poll status/logs and download the owner-scoped artifact when a Kubernetes worker is available.
- Billing, Admin and service health APIs are independently available behind the Gateway.

**Database and service boundaries**
- Identity owns its account database in PostgreSQL 16. On upgrade, the one-shot Compose migration service preserves accounts from the previous SQLite volume before Identity starts.
- Projects, Orchestrator, Billing, Admin, Preview and Android Build each own a separate persistent store/volume. Several of these services still use SQLite single-instance storage, so the current deployment is service-separated but not horizontally scalable across all services.
- Only the API Gateway publishes a host port in the development Compose stack; the other services and PostgreSQL stay on the Docker network.

**What is not finished**
- The Studio chat and file tree are not yet a full code editor or an AI change-request loop; current Save records a workspace checkpoint rather than editing source files.
- Preview is a safe, declarative browser representation of `appam.preview.json`, not a native Android emulator.
- Public GitHub Pages cannot access a local Gateway. Set the repository variable `APPAM_API_BASE` under Settings → Secrets and variables → Actions → Variables to the public HTTPS Gateway URL ending in `/api`; the Pages workflow injects it into every page and fails closed when it is missing. The Gateway must allow the exact Pages origin in `GATEWAY_ALLOWED_ORIGINS`.
- Real APK builds require the independent Android Build API in Kubernetes, an RWX PVC for source/APK files, a separate RWO PVC for its SQLite database, the Identity JWT secret, GHCR pull credentials for both the API and per-build Worker Jobs, and public HTTPS connectivity from the frontend to the Gateway. The Studio button checks Build Service readiness before submitting a real build; it does not simulate success.
- Actual payment settlement requires live Zarinpal merchant configuration. Release-signed APKs require a separate managed signing service; current build target is a debug APK.

The branch CI exercises PostgreSQL account migration/authentication, service API tests, a free OpenAI-compatible AI sandbox, OTP email through Mailpit, and a real Kotlin APK build. A separate Kubernetes worker smoke job validates the full isolated worker path. Check the latest Actions run before treating any in-progress job as complete.

## Repository layout

- `index.html`, `assets/`: GitHub Pages frontend.
- `docs/architecture.md`: service boundaries and request lifecycle.
- `backend/`: initial FastAPI microservice contracts and local Docker Compose setup.
- `.github/workflows/`: CI validation and GitHub Pages deployment.

## Local preview

Open `index.html` in a browser, or run:

```bash
python -m http.server 8000
```

Then visit `http://localhost:8000`.

## Deployment

The public Pages URL and deployment status must be verified from the repository's Actions and Settings → Pages. Publishing the static files alone does not deploy the API or Android Build worker.

Even after the frontend is published, signup, AI generation, billing and APK builds will not work on a public page until the backend services are deployed to a public HTTPS host, repository variable `APPAM_API_BASE` is set to that Gateway URL ending in `/api`, and `GATEWAY_ALLOWED_ORIGINS` includes the exact Pages origin. A local Gateway at `localhost:8080` is only for local development.

The Android Build API and its isolated Worker deploy independently from the Gateway. After configuring the protected GitHub Environment `production` with `KUBE_CONFIG_B64`, `IDENTITY_JWT_SECRET`, `GHCR_USERNAME` and `GHCR_READ_TOKEN`, run the manual `Deploy Android Build to Production` workflow from the default branch. The cluster must provide a default StorageClass supporting `ReadWriteMany` for source/APK data and `ReadWriteOnce` for the controller database, and Projects must be reachable at `projects.appam.svc.cluster.local:8003`. The workflow publishes immutable API and Worker images, creates the GHCR pull secret for the API and per-build Jobs, waits for both PVCs, then updates Gateway `BUILD_URL` to the Build service's cross-namespace DNS name.

## Security requirements before production

- Never expose provider API keys in browser code.
- Run generated builds in isolated, ephemeral workers with CPU, memory, time, network, and filesystem limits.
- Treat user prompts and generated source as untrusted input.
- Keep payment secrets, signing keys, auth secrets, and provider credentials server-side.
- APK signing keys must be encrypted and access-controlled; never package them in the frontend.
