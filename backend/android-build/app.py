from fastapi import FastAPI
from pydantic import BaseModel
app=FastAPI(title="Appam Android Build Service",version="0.1.0")
class BuildRequest(BaseModel):
    project_version_id: str
    variant: str = "debug"
    platform: str = "android"
@app.get("/health")
async def health(): return {"service":"android-build","status":"ok","builder":"not_configured"}
@app.post("/v1/builds",status_code=501)
async def create_build(payload: BuildRequest):
    # Never execute untrusted generated code in this API container. Dispatch to disposable,
    # network-restricted workers with resource quotas and isolated signing infrastructure.
    return {"status":"not_implemented","message":"Isolated Gradle workers are not configured."}
