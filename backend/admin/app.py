"""Appam Admin Service: secure operator control plane."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Generator, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("ADMIN_DATABASE_PATH", "/data/admin.sqlite3")
IDENTITY_URL = os.getenv("IDENTITY_URL", "http://identity:8001").rstrip("/")
PROJECTS_URL = os.getenv("PROJECTS_URL", "http://projects:8003").rstrip("/")
BILLING_URL = os.getenv("BILLING_URL", "http://billing:8004").rstrip("/")
ADMIN_INTERNAL_TOKEN = os.getenv("ADMIN_INTERNAL_TOKEN", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
ALLOWED_ROLES = {"default", "product", "architect", "uiux", "developer", "qa", "debugger", "release"}

if APP_ENV == "production" and (len(ADMIN_INTERNAL_TOKEN) < 32 or any(marker in ADMIN_INTERNAL_TOKEN.lower() for marker in ("local-", "replace-with", "change-this", "example-secret"))):
    raise RuntimeError("ADMIN_INTERNAL_TOKEN must contain at least 32 characters in production.")
if not ADMIN_INTERNAL_TOKEN:
    ADMIN_INTERNAL_TOKEN = "local-admin-internal-token-change-before-production"

app = FastAPI(title="Appam Admin Service", version=SERVICE_VERSION)


def now_ts() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    path = Path(DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


@contextmanager
def db() -> Generator[sqlite3.Connection, None, None]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS model_configs (
          role TEXT PRIMARY KEY, provider TEXT NOT NULL, model_name TEXT NOT NULL,
          input_cost_usd_per_million REAL NOT NULL DEFAULT 0 CHECK(input_cost_usd_per_million>=0),
          output_cost_usd_per_million REAL NOT NULL DEFAULT 0 CHECK(output_cost_usd_per_million>=0),
          enabled INTEGER NOT NULL DEFAULT 1, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS api_usage (
          event_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT NOT NULL DEFAULT '',
          plan_id TEXT NOT NULL DEFAULT '', role TEXT NOT NULL, model_name TEXT NOT NULL,
          prompt_tokens INTEGER NOT NULL CHECK(prompt_tokens>=0),
          completion_tokens INTEGER NOT NULL CHECK(completion_tokens>=0),
          total_tokens INTEGER NOT NULL CHECK(total_tokens>=0),
          cost_microusd INTEGER NOT NULL DEFAULT 0 CHECK(cost_microusd>=0),
          usage_source TEXT NOT NULL DEFAULT 'provider', created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_usage_created ON api_usage(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_usage_user_created ON api_usage(user_id,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_usage_project_created ON api_usage(project_id,created_at DESC);
        CREATE TABLE IF NOT EXISTS admin_audit (
          id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, action TEXT NOT NULL,
          target_id TEXT NOT NULL DEFAULT '', detail_json TEXT NOT NULL DEFAULT '{}',
          created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit(created_at DESC);
        """)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app.router.lifespan_context = lifespan


async def service_request(base_url: str, method: str, path: str, *,
                          headers: dict[str, str] | None = None,
                          params: dict | None = None,
                          json_body: dict | None = None) -> httpx.Response:
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=12.0) as client:
            return await client.request(method, path, headers=headers,
                                        params=params, json=json_body)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503,
                            detail="A dependent Appam service is unavailable.") from exc


def internal_headers() -> dict[str, str]:
    return {"X-Appam-Internal-Token": ADMIN_INTERNAL_TOKEN}


def verify_internal(token: str | None) -> None:
    if not token or not hmac.compare_digest(token, ADMIN_INTERNAL_TOKEN):
        raise HTTPException(status_code=401, detail="Internal service authentication required.")


async def require_admin(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    response = await service_request(
        IDENTITY_URL, "GET", "/v1/auth/me",
        headers={"Authorization": authorization},
    )
    if response.status_code != 200:
        raise HTTPException(status_code=401, detail="Identity rejected the access token.")
    user = response.json().get("user", {})
    if "admin" not in user.get("roles", []):
        raise HTTPException(status_code=403, detail="Administrator role required.")
    return {"id": user.get("id", ""), "authorization": authorization}


def forward_response(response: httpx.Response):
    try:
        payload = response.json()
    except ValueError:
        payload = {"detail": "Dependent service returned an invalid response."}
    if response.status_code >= 400:
        detail = payload.get("detail", payload) if isinstance(payload, dict) else payload
        raise HTTPException(status_code=response.status_code, detail=detail)
    return payload


def audit(actor_id: str, action: str, target_id: str = "",
          detail: dict | None = None) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO admin_audit(id,actor_id,action,target_id,detail_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (str(uuid.uuid4()), actor_id, action, target_id,
             json.dumps(detail or {}, ensure_ascii=False, separators=(",", ":")), now_ts()),
        )


class ModelConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    provider: Literal["openai-compatible"] = "openai-compatible"
    model_name: str = Field(min_length=1, max_length=120,
                            pattern=r"^[A-Za-z0-9._:/-]+$")
    input_cost_usd_per_million: float = Field(default=0, ge=0, le=100000)
    output_cost_usd_per_million: float = Field(default=0, ge=0, le=100000)
    enabled: bool = True


class EnabledRequest(BaseModel):
    enabled: bool


class UsageEvent(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    event_id: str = Field(min_length=8, max_length=160)
    user_id: str = Field(min_length=1, max_length=80)
    project_id: str = Field(default="", max_length=80)
    plan_id: str = Field(default="", max_length=80)
    role: str = Field(pattern=r"^(product|architect|uiux|developer|qa|debugger|release)$")
    model_name: str = Field(min_length=1, max_length=120)
    prompt_tokens: int = Field(ge=0, le=100_000_000)
    completion_tokens: int = Field(ge=0, le=100_000_000)
    total_tokens: int = Field(ge=0, le=200_000_000)
    usage_source: Literal["provider", "estimated"] = "provider"


class PlanUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    amount_rial: int = Field(gt=0, le=10_000_000_000)
    duration_days: int = Field(gt=0, le=3650)
    is_active: bool


@app.get("/health")
async def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"service": "admin", "status": "ok", "version": SERVICE_VERSION}


@app.get("/v1/overview")
async def overview(admin: dict = Depends(require_admin)):
    users_response, projects_response, plans_response = await asyncio.gather(
        service_request(IDENTITY_URL, "GET", "/v1/users",
                       headers={"Authorization": admin["authorization"]},
                       params={"limit": 1, "offset": 0}),
        service_request(PROJECTS_URL, "GET", "/internal/admin/projects",
                       headers=internal_headers(), params={"limit": 1, "offset": 0}),
        service_request(BILLING_URL, "GET", "/internal/plans", headers=internal_headers()),
    )
    users, projects, plans = map(forward_response,
                                 (users_response, projects_response, plans_response))
    with db() as conn:
        usage = conn.execute(
            "SELECT COUNT(*) AS calls,COALESCE(SUM(total_tokens),0) AS tokens,"
            "COALESCE(SUM(cost_microusd),0) AS cost FROM api_usage"
        ).fetchone()
        model_count = conn.execute(
            "SELECT COUNT(*) AS n FROM model_configs WHERE enabled=1"
        ).fetchone()["n"]
    return {
        "users": users.get("total"), "projects": projects.get("total"),
        "plans": len(plans.get("plans", [])), "enabled_models": model_count,
        "api_calls": usage["calls"], "total_tokens": usage["tokens"],
        "estimated_cost_usd": usage["cost"] / 1_000_000,
    }


@app.get("/v1/users")
async def list_users(admin: dict = Depends(require_admin),
                     limit: int = Query(default=50, ge=1, le=100),
                     offset: int = Query(default=0, ge=0)):
    response = await service_request(
        IDENTITY_URL, "GET", "/v1/users",
        headers={"Authorization": admin["authorization"]},
        params={"limit": limit, "offset": offset},
    )
    return forward_response(response)


@app.patch("/v1/users/{user_id}/status")
async def set_user_status(user_id: str, payload: EnabledRequest,
                          admin: dict = Depends(require_admin)):
    response = await service_request(
        IDENTITY_URL, "PATCH", f"/v1/users/{user_id}/status",
        headers={"Authorization": admin["authorization"]},
        json_body={"is_active": payload.enabled},
    )
    result = forward_response(response)
    audit(admin["id"], "user.status", user_id, {"is_active": payload.enabled})
    return result


@app.put("/v1/users/{user_id}/role")
async def assign_user_role(user_id: str, payload: dict,
                           admin: dict = Depends(require_admin)):
    if payload.get("role") not in ("user", "admin"):
        raise HTTPException(status_code=422, detail="Unknown role.")
    response = await service_request(
        IDENTITY_URL, "PUT", f"/v1/users/{user_id}/role",
        headers={"Authorization": admin["authorization"]},
        json_body={"role": payload["role"]},
    )
    result = forward_response(response)
    audit(admin["id"], "user.role.assign", user_id, {"role": payload["role"]})
    return result


@app.delete("/v1/users/{user_id}/role/{role_name}")
async def remove_user_role(user_id: str, role_name: str,
                           admin: dict = Depends(require_admin)):
    response = await service_request(
        IDENTITY_URL, "DELETE", f"/v1/users/{user_id}/role/{role_name}",
        headers={"Authorization": admin["authorization"]},
    )
    result = forward_response(response)
    audit(admin["id"], "user.role.remove", user_id, {"role": role_name})
    return result


@app.get("/v1/projects")
async def list_projects(admin: dict = Depends(require_admin),
                        limit: int = Query(default=50, ge=1, le=100),
                        offset: int = Query(default=0, ge=0)):
    response = await service_request(
        PROJECTS_URL, "GET", "/internal/admin/projects",
        headers=internal_headers(), params={"limit": limit, "offset": offset},
    )
    return forward_response(response)


@app.get("/v1/models")
async def list_models(_admin: dict = Depends(require_admin)):
    with db() as conn:
        rows = conn.execute("SELECT * FROM model_configs ORDER BY role").fetchall()
        return {"items": [dict(row) for row in rows]}


@app.put("/v1/models/{role}")
async def upsert_model(role: str, payload: ModelConfigRequest,
                       admin: dict = Depends(require_admin)):
    if role not in ALLOWED_ROLES:
        raise HTTPException(status_code=404, detail="Unknown agent role.")
    timestamp = now_ts()
    with db() as conn:
        conn.execute(
            """INSERT INTO model_configs
               (role,provider,model_name,input_cost_usd_per_million,
                output_cost_usd_per_million,enabled,updated_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(role) DO UPDATE SET provider=excluded.provider,
               model_name=excluded.model_name,
               input_cost_usd_per_million=excluded.input_cost_usd_per_million,
               output_cost_usd_per_million=excluded.output_cost_usd_per_million,
               enabled=excluded.enabled,updated_at=excluded.updated_at""",
            (role, payload.provider, payload.model_name,
             payload.input_cost_usd_per_million, payload.output_cost_usd_per_million,
             int(payload.enabled), timestamp),
        )
        row = conn.execute("SELECT * FROM model_configs WHERE role=?", (role,)).fetchone()
    audit(admin["id"], "model.upsert", role,
          {"model_name": payload.model_name, "enabled": payload.enabled})
    return {"model": dict(row)}


@app.patch("/v1/models/{role}/status")
async def set_model_status(role: str, payload: EnabledRequest,
                           admin: dict = Depends(require_admin)):
    if role not in ALLOWED_ROLES:
        raise HTTPException(status_code=404, detail="Unknown agent role.")
    with db() as conn:
        changed = conn.execute(
            "UPDATE model_configs SET enabled=?,updated_at=? WHERE role=?",
            (int(payload.enabled), now_ts(), role),
        )
        if changed.rowcount == 0:
            raise HTTPException(status_code=404, detail="Model configuration not found.")
        row = conn.execute("SELECT * FROM model_configs WHERE role=?", (role,)).fetchone()
    audit(admin["id"], "model.status", role, {"enabled": payload.enabled})
    return {"model": dict(row)}


@app.get("/v1/pricing")
async def list_pricing(_admin: dict = Depends(require_admin)):
    response = await service_request(BILLING_URL, "GET", "/internal/plans",
                                     headers=internal_headers())
    return forward_response(response)


@app.put("/v1/pricing/{plan_id}")
async def update_pricing(plan_id: str, payload: PlanUpdateRequest,
                         admin: dict = Depends(require_admin)):
    response = await service_request(
        BILLING_URL, "PUT", f"/internal/plans/{plan_id}",
        headers=internal_headers(), json_body=payload.model_dump(),
    )
    result = forward_response(response)
    audit(admin["id"], "pricing.update", plan_id, payload.model_dump())
    return result


@app.get("/v1/usage")
async def list_usage(_admin: dict = Depends(require_admin),
                     user_id: str | None = None, project_id: str | None = None,
                     since: int | None = Query(default=None, ge=0),
                     until: int | None = Query(default=None, ge=0),
                     limit: int = Query(default=50, ge=1, le=100),
                     offset: int = Query(default=0, ge=0)):
    clauses, values = [], []
    if user_id:
        clauses.append("user_id=?")
        values.append(user_id)
    if project_id:
        clauses.append("project_id=?")
        values.append(project_id)
    if since is not None:
        clauses.append("created_at>=?")
        values.append(since)
    if until is not None:
        clauses.append("created_at<=?")
        values.append(until)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM api_usage" + where +
            " ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (*values, limit, offset),
        ).fetchall()
        totals = conn.execute(
            "SELECT COUNT(*) AS calls,COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,"
            "COALESCE(SUM(completion_tokens),0) AS completion_tokens,"
            "COALESCE(SUM(total_tokens),0) AS total_tokens,"
            "COALESCE(SUM(cost_microusd),0) AS cost_microusd FROM api_usage" + where,
            values,
        ).fetchone()
        return {"items": [dict(row) for row in rows], "totals": dict(totals),
                "limit": limit, "offset": offset}


@app.get("/v1/audit")
async def list_audit(_admin: dict = Depends(require_admin),
                     limit: int = Query(default=50, ge=1, le=100)):
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM admin_audit ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["detail"] = json.loads(item.pop("detail_json"))
            items.append(item)
        return {"items": items}


@app.get("/internal/models/{role}")
async def internal_model(role: str,
                         token: str | None = Header(default=None, alias="X-Appam-Internal-Token")):
    verify_internal(token)
    if role not in ALLOWED_ROLES:
        raise HTTPException(status_code=404, detail="Unknown agent role.")
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM model_configs WHERE role=? AND enabled=1", (role,)
        ).fetchone()
        if not row and role != "default":
            row = conn.execute(
                "SELECT * FROM model_configs WHERE role='default' AND enabled=1"
            ).fetchone()
        if not row:
            return {"configured": False}
        return {"configured": True, "provider": row["provider"],
                "model_name": row["model_name"]}


@app.post("/internal/usage", status_code=202)
async def record_usage(payload: UsageEvent,
                       token: str | None = Header(default=None, alias="X-Appam-Internal-Token")):
    verify_internal(token)
    if payload.total_tokens != payload.prompt_tokens + payload.completion_tokens:
        raise HTTPException(
            status_code=422,
            detail="total_tokens must equal prompt_tokens + completion_tokens.",
        )
    with db() as conn:
        previous = conn.execute(
            "SELECT event_id FROM api_usage WHERE event_id=?", (payload.event_id,)
        ).fetchone()
        if previous:
            return {"accepted": True, "duplicate": True, "event_id": payload.event_id}
        config = conn.execute(
            "SELECT * FROM model_configs WHERE role=?", (payload.role,)
        ).fetchone()
        input_rate = config["input_cost_usd_per_million"] if config else 0
        output_rate = config["output_cost_usd_per_million"] if config else 0
        cost_microusd = round(
            payload.prompt_tokens * input_rate + payload.completion_tokens * output_rate
        )
        conn.execute(
            """INSERT INTO api_usage
               (event_id,user_id,project_id,plan_id,role,model_name,prompt_tokens,
                completion_tokens,total_tokens,cost_microusd,usage_source,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (payload.event_id, payload.user_id, payload.project_id, payload.plan_id,
             payload.role, payload.model_name, payload.prompt_tokens,
             payload.completion_tokens, payload.total_tokens, cost_microusd,
             payload.usage_source, now_ts()),
        )
    return {"accepted": True, "duplicate": False, "event_id": payload.event_id}
