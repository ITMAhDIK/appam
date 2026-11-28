# Backend services

Initial independently deployable FastAPI service contracts. These are scaffolds, not production-ready integrations.

## Run locally
```bash
docker compose up --build
```

Gateway: http://localhost:8080/health
Identity: http://localhost:8001/health
Orchestrator: http://localhost:8002/health
Projects: http://localhost:8003/health
Billing: http://localhost:8004/health
Android Build: http://localhost:8005/health

Do not expose this development stack directly to the public internet. Real authentication, provider adapters, persistence, payments, and isolated Gradle workers must be implemented before production.
