from enum import Enum
from fastapi import FastAPI
from pydantic import BaseModel, Field
app=FastAPI(title="Appam AI Orchestrator",version="0.1.0")
class RunState(str,Enum):
    planning="planning"; awaiting_approval="awaiting_approval"; approved="approved"; revision_requested="revision_requested"
class PlanRequest(BaseModel):
    project_id: str
    idea: str = Field(min_length=20,max_length=12000)
    model: str = "auto"
    selected_agents: list[str] = []
@app.get("/health")
async def health(): return {"service":"orchestrator","status":"ok"}
@app.post("/v1/plans",status_code=501)
async def create_plan(payload: PlanRequest):
    # TODO: call server-side model adapters and return a structured, versioned proposal.
    return {"status":"not_implemented","state":RunState.awaiting_approval,"message":"Model provider adapter is not configured."}
@app.post("/v1/plans/{plan_id}/approve",status_code=501)
async def approve_plan(plan_id: str):
    # Approval must be authenticated, auditable, idempotent, and explicit.
    return {"status":"not_implemented","plan_id":plan_id}
@app.post("/v1/plans/{plan_id}/changes",status_code=501)
async def request_changes(plan_id: str): return {"status":"not_implemented","plan_id":plan_id}
