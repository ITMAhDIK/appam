from fastapi import FastAPI
from pydantic import BaseModel, Field
app=FastAPI(title="Appam Billing Service",version="0.1.0")
class CheckoutRequest(BaseModel):
    plan_id: str
    idempotency_key: str = Field(min_length=12,max_length=128)
@app.get("/health")
async def health(): return {"service":"billing","status":"ok"}
@app.get("/v1/plans")
async def plans():
    # Demo amounts are configurable placeholders, not live offers.
    return {"currency":"IRR","demo":True,"plans":[{"id":"pro-monthly","price":4990000},{"id":"builder-monthly","price":12900000}]}
@app.post("/v1/checkout",status_code=501)
async def checkout(payload: CheckoutRequest):
    # TODO: create an idempotent payment intent and verify signed provider callbacks.
    return {"status":"not_implemented","plan_id":payload.plan_id}
