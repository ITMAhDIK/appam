from fastapi import FastAPI
from pydantic import BaseModel, Field
app=FastAPI(title="Appam Project Service",version="0.1.0")
class ProjectCreate(BaseModel):
    name: str = Field(min_length=1,max_length=100)
    platform: str = "android-kotlin"
@app.get("/health")
async def health(): return {"service":"projects","status":"ok"}
@app.post("/v1/projects",status_code=501)
async def create_project(payload: ProjectCreate):
    # TODO: enforce ownership and persist project/version metadata.
    return {"status":"not_implemented","project":payload.model_dump()}
