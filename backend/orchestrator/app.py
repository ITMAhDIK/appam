"""Appam Orchestrator: approval-gated agent execution into Project & Workspace."""
from __future__ import annotations
import json, os, re, sqlite3, time, uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import AsyncGenerator, Generator
import httpx, jwt
from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from ai_engine import AIConfigurationError, AIProviderError, AgentOutputError, run_agent_pipeline

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("ORCHESTRATOR_DATABASE_PATH", "/data/orchestrator.sqlite3")
PROJECTS_URL = os.getenv("PROJECTS_URL", "http://projects:8003").rstrip("/")
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
if APP_ENV == "production" and len(JWT_SECRET) < 32:
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

app = FastAPI(title="Appam AI Orchestrator", version=SERVICE_VERSION)
def now_ts(): return int(time.time())
def connect():
    path = Path(DATABASE_PATH); path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15); conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON"); conn.execute("PRAGMA busy_timeout=15000")
    return conn

@contextmanager
def db() -> Generator[sqlite3.Connection, None, None]:
    conn = connect()
    try:
        yield conn; conn.commit()
    except Exception:
        conn.rollback(); raise
    finally: conn.close()

def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS plans (
          id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT NOT NULL,
          project_name TEXT NOT NULL, idea TEXT NOT NULL, feedback TEXT NOT NULL DEFAULT '',
          selected_agents_json TEXT NOT NULL, files_json TEXT NOT NULL, state TEXT NOT NULL,
          revision INTEGER NOT NULL DEFAULT 1, result_json TEXT,
          created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
          agent_results_json TEXT NOT NULL DEFAULT '{}', provider_model TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_plans_owner_updated ON plans(owner_id, updated_at DESC);
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(plans)").fetchall()}
        if "agent_results_json" not in columns:
            conn.execute("ALTER TABLE plans ADD COLUMN agent_results_json TEXT NOT NULL DEFAULT '{}'")
        if "provider_model" not in columns:
            conn.execute("ALTER TABLE plans ADD COLUMN provider_model TEXT NOT NULL DEFAULT ''")

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield
app.router.lifespan_context = lifespan

def current_user(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Authentication required.")
    try:
        claims = jwt.decode(authorization[7:].strip(), JWT_SECRET,
                            algorithms=["HS256"], issuer="appam-identity")
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Invalid access claims")
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Access token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid access token.")
    return {"id": claims["sub"]}

async def get_projects_client() -> AsyncGenerator[httpx.AsyncClient, None]:
    async with httpx.AsyncClient(base_url=PROJECTS_URL, timeout=20.0) as client:
        yield client

class PlanRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    project_id: str = Field(min_length=1, max_length=80)
    idea: str = Field(min_length=20, max_length=12000)
    model: str = Field(default="appam-managed", max_length=80)
    selected_agents: list[str] = Field(
        default_factory=lambda: ["product", "architect", "uiux", "developer", "qa"],
        min_length=1, max_length=8)

class ChangeRequest(BaseModel):
    feedback: str = Field(min_length=5, max_length=2000)

AGENTS = {"product", "architect", "uiux", "developer", "qa", "debugger", "release"}

def safe_package(name: str):
    slug = re.sub(r"[^a-z0-9]+", "", name.lower())[:24] or "generatedapp"
    if slug[0].isdigit(): slug = "app" + slug
    return f"com.appam.{slug}"

def build_agent_files(project_name: str, idea: str, feedback: str = ""):
    """Built-in deterministic developer agent; managed LLM provider is a future adapter."""
    package = safe_package(project_name)
    kotlin_idea = json.dumps(idea + (f"\n\nRevision requested: {feedback}" if feedback else ""),
                             ensure_ascii=True)
    main_activity = f'''package {package}
import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.widget.TextView
class MainActivity : Activity() {{
    override fun onCreate(savedInstanceState: Bundle?) {{
        super.onCreate(savedInstanceState)
        val content = TextView(this).apply {{
            text = {kotlin_idea}
            textSize = 18f
            gravity = Gravity.CENTER
            setPadding(32, 32, 32, 32)
        }}
        setContentView(content)
    }}
}}
'''
    safe_name = re.sub(r"[^A-Za-z0-9_-]", "", project_name)[:40] or "AppamProject"
    readme = f"""# {project_name}

Generated by Appam's built-in Developer Agent.

## Product idea
{idea}

## Requested revision
{feedback or "No revision requested."}

## Build
Open this project in Android Studio. APK compilation belongs to the Android Build phase.
"""
    return [
      {"path":"settings.gradle.kts","content":'pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }\n'
       'dependencyResolutionManagement { repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS); repositories { google(); mavenCentral() } }\n'
       f'rootProject.name = "{safe_name}"\ninclude(":app")',"content_type":"text/x-gradle"},
      {"path":"build.gradle.kts","content":'plugins { id("com.android.application") version "8.7.3" apply false; id("org.jetbrains.kotlin.android") version "2.0.21" apply false }\n',"content_type":"text/x-gradle"},
      {"path":"app/build.gradle.kts","content":'plugins { id("com.android.application"); id("org.jetbrains.kotlin.android") }\n\n'
       f'android {{ namespace = "{package}"; compileSdk = 35; defaultConfig {{ applicationId = "{package}"; minSdk = 23; targetSdk = 35; versionCode = 1; versionName = "1.0" }} }}\n',"content_type":"text/x-gradle"},
      {"path":"app/src/main/AndroidManifest.xml","content":f'<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:theme="@android:style/Theme.Material.Light.NoActionBar" android:label="{safe_name}"><activity android:name="{package}.MainActivity" android:exported="true"><intent-filter><action android:name="android.intent.action.MAIN"/><category android:name="android.intent.category.LAUNCHER"/></intent-filter></activity></application></manifest>',"content_type":"application/xml"},
      {"path":"app/src/main/java/"+package.replace(".","/")+"/MainActivity.kt","content":main_activity,"content_type":"text/x-kotlin"},
      {"path":"README.md","content":readme,"content_type":"text/markdown"}
    ]

def plan_view(row):
    files = json.loads(row["files_json"])
    return {"id":row["id"],"project_id":row["project_id"],"project_name":row["project_name"],
      "state":row["state"],"revision":row["revision"],
      "selected_agents":json.loads(row["selected_agents_json"]),
      "files":[{"path":f["path"],"content_type":f["content_type"],
                "size_bytes":len(f["content"].encode("utf-8"))} for f in files],
      "created_at":row["created_at"],"updated_at":row["updated_at"],
      "agent_results":json.loads(row["agent_results_json"]),"provider_model":row["provider_model"],
      "result":json.loads(row["result_json"]) if row["result_json"] else None}

def owned_plan(conn, plan_id, owner_id):
    row=conn.execute("SELECT * FROM plans WHERE id=? AND owner_id=?",(plan_id,owner_id)).fetchone()
    if not row: raise HTTPException(404,"Plan not found.")
    return row

async def require_owned_project(projects, project_id, authorization):
    try:
        response=await projects.get(f"/v1/projects/{project_id}",headers={"Authorization":authorization})
    except httpx.HTTPError as exc:
        raise HTTPException(503,"Project service is unavailable.") from exc
    if response.status_code==404: raise HTTPException(404,"Project not found.")
    if response.status_code==401: raise HTTPException(401,"Project service rejected authentication.")
    if response.status_code>=500: raise HTTPException(503,"Project service is temporarily unavailable.")
    if response.status_code!=200: raise HTTPException(502,"Unexpected Project service response.")
    return response.json()["project"]

@app.get("/health")
async def health():
    with db() as conn: conn.execute("SELECT 1")
    return {"service":"orchestrator","status":"ok","version":SERVICE_VERSION}

@app.post("/v1/plans",status_code=status.HTTP_201_CREATED)
async def create_plan(payload:PlanRequest, authorization:str|None=Header(default=None),
                      user:dict=Depends(current_user),
                      projects:httpx.AsyncClient=Depends(get_projects_client)):
    unknown=sorted(set(payload.selected_agents)-AGENTS)
    if unknown: raise HTTPException(422,f"Unknown agents: {', '.join(unknown)}")
    project=await require_owned_project(projects,payload.project_id,authorization)
    try:
        pipeline=await run_agent_pipeline(project_name=project["name"],idea=payload.idea,
          selected_agents=payload.selected_agents,model_hint=payload.model)
    except AIConfigurationError as exc:
        raise HTTPException(503,str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(503,str(exc)) from exc
    except AgentOutputError as exc:
        raise HTTPException(502,str(exc)) from exc
    files=pipeline["files"]
    plan_id,timestamp=str(uuid.uuid4()),now_ts()
    with db() as conn:
        conn.execute("""INSERT INTO plans(id,owner_id,project_id,project_name,idea,
          selected_agents_json,files_json,state,revision,created_at,updated_at,agent_results_json,provider_model)
          VALUES(?,?,?,?,?,?,?,'awaiting_approval',1,?,?,?,?)""",
          (plan_id,user["id"],payload.project_id,project["name"],payload.idea,
           json.dumps(payload.selected_agents),json.dumps(files,ensure_ascii=False),timestamp,timestamp,
           json.dumps(pipeline["agent_results"],ensure_ascii=False),pipeline["provider_model"]))
        row=conn.execute("SELECT * FROM plans WHERE id=?",(plan_id,)).fetchone()
        return {"plan":plan_view(row),"proposal":{
          "project_name":project["name"],
          "summary":str(pipeline["agent_results"].get("product", "AI-generated project proposal"))[:2000],
          "approval_required":True,"execution_engine":pipeline["execution_engine"],
          "external_ai_provider_configured":True}}

@app.get("/v1/plans")
async def list_plans(user:dict=Depends(current_user),limit:int=50,offset:int=0):
    if not 1<=limit<=100 or offset<0: raise HTTPException(400,"Invalid pagination.")
    with db() as conn:
        rows=conn.execute("SELECT * FROM plans WHERE owner_id=? ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                          (user["id"],limit,offset)).fetchall()
        total=conn.execute("SELECT COUNT(*) AS n FROM plans WHERE owner_id=?",(user["id"],)).fetchone()["n"]
        return {"items":[plan_view(r) for r in rows],"total":total,"limit":limit,"offset":offset}

@app.get("/v1/plans/{plan_id}")
async def get_plan(plan_id:str,user:dict=Depends(current_user)):
    with db() as conn: return {"plan":plan_view(owned_plan(conn,plan_id,user["id"]))}

@app.post("/v1/plans/{plan_id}/approve")
async def approve_plan(plan_id:str,authorization:str|None=Header(default=None),
                       user:dict=Depends(current_user),
                       projects:httpx.AsyncClient=Depends(get_projects_client)):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row=owned_plan(conn,plan_id,user["id"])
        if row["state"]=="applied": return {"plan":plan_view(row)}
        if row["state"] not in ("awaiting_approval","applying"):
            raise HTTPException(409,f"Plan cannot be approved from state {row['state']}.")
        if row["state"]=="awaiting_approval":
            conn.execute("UPDATE plans SET state='applying',updated_at=? WHERE id=?",(now_ts(),plan_id))
        project_id,files,revision=row["project_id"],json.loads(row["files_json"]),row["revision"]
    try:
        response=await projects.put(f"/v1/projects/{project_id}/workspace/batch",
          headers={"Authorization":authorization or ""},
          json={"batch_id":plan_id,"message":f"Agent execution plan {plan_id} revision {revision}","files":files})
    except httpx.HTTPError as exc:
        raise HTTPException(503,"Workspace service is unavailable; retry approval.") from exc
    if response.status_code==401: raise HTTPException(401,"Workspace service rejected authentication.")
    if response.status_code==404: raise HTTPException(404,"Project not found.")
    if response.status_code>=500: raise HTTPException(503,"Workspace service failed; retry approval.")
    if response.status_code not in (200,201): raise HTTPException(502,"Workspace service rejected agent batch.")
    result=response.json()
    with db() as conn:
        conn.execute("UPDATE plans SET state='applied',result_json=?,updated_at=? WHERE id=? AND owner_id=?",
          (json.dumps(result),now_ts(),plan_id,user["id"]))
        return {"plan":plan_view(owned_plan(conn,plan_id,user["id"]))}

@app.post("/v1/plans/{plan_id}/changes")
async def request_changes(plan_id:str,payload:ChangeRequest,user:dict=Depends(current_user)):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row=owned_plan(conn,plan_id,user["id"])
        if row["state"] not in ("awaiting_approval","revision_requested"):
            raise HTTPException(409,"Changes can only be requested before execution.")
        project_name,idea= row["project_name"],row["idea"]
        selected=json.loads(row["selected_agents_json"])
    try:
        pipeline=await run_agent_pipeline(project_name=project_name,idea=idea,
          selected_agents=selected,feedback=payload.feedback)
    except AIConfigurationError as exc:
        raise HTTPException(503,str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(503,str(exc)) from exc
    except AgentOutputError as exc:
        raise HTTPException(502,str(exc)) from exc
    with db() as conn:
        conn.execute("""UPDATE plans SET feedback=?,files_json=?,agent_results_json=?,provider_model=?,
          state='awaiting_approval',revision=revision+1,updated_at=? WHERE id=? AND owner_id=?""",
          (payload.feedback,json.dumps(pipeline["files"],ensure_ascii=False),
           json.dumps(pipeline["agent_results"],ensure_ascii=False),pipeline["provider_model"],
           now_ts(),plan_id,user["id"]))
        return {"plan":plan_view(owned_plan(conn,plan_id,user["id"]))}
