import os
from fastapi import FastAPI, HTTPException
import httpx

app = FastAPI(title="Appam API Gateway", version="0.1.0")
ROUTES = {
    "identity": os.getenv("IDENTITY_URL", "http://identity:8001"),
    "orchestrator": os.getenv("ORCHESTRATOR_URL", "http://orchestrator:8002"),
    "projects": os.getenv("PROJECTS_URL", "http://projects:8003"),
    "billing": os.getenv("BILLING_URL", "http://billing:8004"),
    "build": os.getenv("BUILD_URL", "http://android-build:8005"),
}

@app.get("/health")
async def health():
    return {"service": "gateway", "status": "ok", "version": "0.1.0"}

@app.get("/health/services")
async def services_health():
    results = {}
    async with httpx.AsyncClient(timeout=2.0) as client:
        for name, base in ROUTES.items():
            try:
                response = await client.get(f"{base}/health")
                results[name] = {"status": "ok" if response.is_success else "unhealthy"}
            except httpx.HTTPError:
                results[name] = {"status": "unavailable"}
    return results

@app.api_route("/api/{service}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(service: str, path: str):
    if service not in ROUTES:
        raise HTTPException(status_code=404, detail="Unknown service")
    # Scaffold: production routing must enforce auth, scopes, allowlisted headers,
    # rate limits, request size limits, and strict upstream route policies.
    raise HTTPException(status_code=501, detail="Authenticated proxy routing is not configured yet.")
