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

This branch contains an interactive product prototype and initial microservice scaffolding. The website includes a landing page, sign-in/sign-up mock, project idea form, proposal approval/revision flow, agent overview, and demo pricing.

**Not connected yet:** the landing-page authentication UI is not wired to the backend; real SMS/email delivery, AI provider APIs, persistent project workspaces, live emulator preview, payments, and APK compilation remain future work. The Identity backend API is implemented with automated tests, but production deployment still requires a real OTP delivery provider, PostgreSQL, and secret management.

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

The Pages workflow deploys the repository root from `main` or the foundation preview branch. Enable GitHub Pages in repository Settings → Pages → Build and deployment → Source: GitHub Actions.

## Security requirements before production

- Never expose provider API keys in browser code.
- Run generated builds in isolated, ephemeral workers with CPU, memory, time, network, and filesystem limits.
- Treat user prompts and generated source as untrusted input.
- Keep payment secrets, signing keys, auth secrets, and provider credentials server-side.
- APK signing keys must be encrypted and access-controlled; never package them in the frontend.
