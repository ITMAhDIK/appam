"""Appam Orchestrator: approval-gated agent execution into Project & Workspace."""
from __future__ import annotations
import json, os, re, sqlite3, time, uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import AsyncGenerator, Generator
import httpx, jwt
from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from ai_engine import AIConfigurationError, AIProviderError, AgentOutputError, run_agent_pipeline, run_conversation_agent

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("ORCHESTRATOR_DATABASE_PATH", "/data/orchestrator.sqlite3")
PROJECTS_URL = os.getenv("PROJECTS_URL", "http://projects:8003").rstrip("/")
ADMIN_URL = os.getenv("ADMIN_URL", "http://admin:8007").rstrip("/")
ADMIN_INTERNAL_TOKEN = os.getenv("ADMIN_INTERNAL_TOKEN", "").strip()
STUDIO_MAX_CONTEXT_BYTES = int(os.getenv("STUDIO_MAX_CONTEXT_BYTES", "262144"))
if not 65536 <= STUDIO_MAX_CONTEXT_BYTES <= 2097152:
    raise RuntimeError("STUDIO_MAX_CONTEXT_BYTES must be between 64 KiB and 2 MiB.")

_SECRET_ASSIGNMENT = re.compile(
    r"""(?im)["']?\b(?:api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|password|passwd|secret|secret[_-]?access[_-]?key|private[_-]?key)\b["']?\s*[:=]\s*["']([^"']{12,})["']"""
)
_KNOWN_SECRET_TOKEN = re.compile(
    r"(?i)\b(?:sk-[a-z0-9]{20,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|xox[baprs]-[a-z0-9-]{20,}|AKIA[A-Z0-9]{16})\b"
)


def workspace_file_contains_secret(path: str, content: str) -> bool:
    """Fail closed instead of sending likely credentials to an external model provider."""
    name = path.rsplit("/", 1)[-1].lower()
    protected_names = {
        ".env", ".env.local", ".env.production", ".env.development",
        "credentials.json", "secrets.json", "id_rsa", "id_ed25519",
    }
    protected_suffixes = (".jks", ".keystore", ".p12", ".pfx", ".pem")
    if name in protected_names or (name.startswith(".env.") and name not in {".env.example", ".env.sample"}):
        return True
    if name.endswith(protected_suffixes):
        return True
    if re.search(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", content):
        return True
    if _KNOWN_SECRET_TOKEN.search(content):
        return True
    for match in _SECRET_ASSIGNMENT.finditer(content):
        value = match.group(1).strip().lower()
        if value.startswith(("your_", "your-", "example", "replace", "change", "placeholder", "dummy", "<")):
            continue
        return True
    return False


JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
if APP_ENV == "production" and (
    len(JWT_SECRET) < 32
    or any(marker in JWT_SECRET.lower() for marker in ("replace-with", "change-this", "local-development", "example-secret"))
):
    raise RuntimeError("Set a unique random IDENTITY_JWT_SECRET of at least 32 characters before production.")
if APP_ENV == "production" and (
    len(ADMIN_INTERNAL_TOKEN) < 32
    or any(marker in ADMIN_INTERNAL_TOKEN.lower() for marker in ("local-", "replace-with", "change-this", "example-secret"))
):
    raise RuntimeError("Set a unique random ADMIN_INTERNAL_TOKEN of at least 32 characters before production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

app = FastAPI(title="Appam AI Orchestrator", version=SERVICE_VERSION)
def now_ts(): return int(time.time())
def connect():
    path = Path(DATABASE_PATH); path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15); conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON"); conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA journal_mode=WAL"); conn.execute("PRAGMA synchronous=FULL")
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
        CREATE TABLE IF NOT EXISTS studio_conversations (
          id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT NOT NULL,
          title TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_studio_conversations_owner_project
          ON studio_conversations(owner_id, project_id, updated_at DESC);
        CREATE TABLE IF NOT EXISTS studio_messages (
          id TEXT PRIMARY KEY,
          conversation_id TEXT NOT NULL REFERENCES studio_conversations(id) ON DELETE CASCADE,
          owner_id TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
          content TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'completed',
          metadata_json TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_studio_messages_conversation_time
          ON studio_messages(conversation_id, created_at);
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


class StudioConversationCreate(BaseModel):
    title: str | None = Field(default=None, max_length=120)


class StudioChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    mode: str = Field(default="edit", pattern=r"^(chat|edit)$")
    conversation_id: str | None = Field(default=None, min_length=1, max_length=80)

AGENTS = {"product", "architect", "uiux", "developer", "qa", "debugger", "release"}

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

async def publish_usage_records(pipeline: dict, user_id: str,
                               project_id: str, plan_id: str) -> None:
    """Best-effort metering; generation and approval never depend on Admin availability."""
    if not ADMIN_INTERNAL_TOKEN:
        return
    records = pipeline.get("usage_records", [])
    if not isinstance(records, list) or not records:
        return
    try:
        async with httpx.AsyncClient(base_url=ADMIN_URL, timeout=3.0) as client:
            for record in records:
                prompt_tokens = max(0, int(record.get("prompt_tokens", 0)))
                completion_tokens = max(0, int(record.get("completion_tokens", 0)))
                await client.post(
                    "/internal/usage",
                    headers={"X-Appam-Internal-Token": ADMIN_INTERNAL_TOKEN},
                    json={
                        "event_id": record.get("event_id") or str(uuid.uuid4()),
                        "user_id": user_id,
                        "project_id": project_id,
                        "plan_id": plan_id,
                        "role": record.get("role", "product"),
                        "model_name": record.get("model_name", "unknown"),
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": prompt_tokens + completion_tokens,
                        "usage_source": record.get("usage_source", "estimated"),
                    },
                )
    except (httpx.HTTPError, TypeError, ValueError):
        # A transactional outbox/retry worker is a production hardening step.
        return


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


def owned_studio_conversation(conn, conversation_id: str, project_id: str, owner_id: str):
    row = conn.execute(
        "SELECT * FROM studio_conversations WHERE id=? AND project_id=? AND owner_id=?",
        (conversation_id, project_id, owner_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Studio conversation not found.")
    return row


@app.get("/v1/projects/{project_id}/conversations")
async def list_studio_conversations(project_id: str,
        authorization: str | None = Header(default=None),
        user: dict = Depends(current_user),
        projects: httpx.AsyncClient = Depends(get_projects_client)):
    await require_owned_project(projects, project_id, authorization)
    with db() as conn:
        rows = conn.execute(
            """SELECT c.id,c.project_id,c.title,c.created_at,c.updated_at,
                      COUNT(m.id) AS message_count
               FROM studio_conversations c LEFT JOIN studio_messages m ON m.conversation_id=c.id
               WHERE c.owner_id=? AND c.project_id=?
               GROUP BY c.id ORDER BY c.updated_at DESC LIMIT 100""",
            (user["id"], project_id),
        ).fetchall()
        return {"items": [dict(row) for row in rows]}


@app.post("/v1/projects/{project_id}/conversations", status_code=201)
async def create_studio_conversation(project_id: str, payload: StudioConversationCreate,
        authorization: str | None = Header(default=None),
        user: dict = Depends(current_user),
        projects: httpx.AsyncClient = Depends(get_projects_client)):
    await require_owned_project(projects, project_id, authorization)
    timestamp = now_ts()
    conversation_id = str(uuid.uuid4())
    title = (payload.title or "گفتگوی جدید").strip()[:120] or "گفتگوی جدید"
    with db() as conn:
        conn.execute(
            "INSERT INTO studio_conversations(id,owner_id,project_id,title,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (conversation_id, user["id"], project_id, title, timestamp, timestamp),
        )
    return {"conversation": {"id": conversation_id, "project_id": project_id,
            "title": title, "created_at": timestamp, "updated_at": timestamp, "message_count": 0}}


@app.get("/v1/projects/{project_id}/conversations/{conversation_id}/messages")
async def list_studio_messages(project_id: str, conversation_id: str,
        authorization: str | None = Header(default=None),
        user: dict = Depends(current_user),
        projects: httpx.AsyncClient = Depends(get_projects_client)):
    await require_owned_project(projects, project_id, authorization)
    with db() as conn:
        owned_studio_conversation(conn, conversation_id, project_id, user["id"])
        rows = conn.execute(
            """SELECT id,role,content,status,metadata_json,created_at
               FROM studio_messages WHERE conversation_id=? AND owner_id=?
               ORDER BY rowid LIMIT 500""",
            (conversation_id, user["id"]),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
            items.append(item)
        return {"items": items, "conversation_id": conversation_id}


@app.post("/v1/projects/{project_id}/chat")
async def studio_chat(project_id: str, payload: StudioChatRequest,
                      authorization: str | None = Header(default=None),
                      user: dict = Depends(current_user),
                      projects: httpx.AsyncClient = Depends(get_projects_client)):
    """Persist each Studio turn and apply only QA-approved changes to the owned Workspace."""
    project = await require_owned_project(projects, project_id, authorization)
    timestamp = now_ts()
    conversation_id = payload.conversation_id
    with db() as conn:
        if conversation_id:
            owned_studio_conversation(conn, conversation_id, project_id, user["id"])
        else:
            conversation_id = str(uuid.uuid4())
            title = payload.message.strip()[:72] or "گفتگوی جدید"
            conn.execute(
                "INSERT INTO studio_conversations(id,owner_id,project_id,title,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (conversation_id, user["id"], project_id, title, timestamp, timestamp),
            )
        user_message_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO studio_messages(id,conversation_id,owner_id,role,content,status,created_at)
               VALUES(?,?,?,'user',?,'processing',?)""",
            (user_message_id, conversation_id, user["id"], payload.message, timestamp),
        )
        conn.execute(
            """UPDATE studio_conversations SET
               title=CASE WHEN title='گفتگوی جدید' THEN ? ELSE title END, updated_at=?
               WHERE id=?""",
            (payload.message.strip()[:72], timestamp, conversation_id),
        )

    if payload.mode == "chat":
        with db() as conn:
            previous_rows = conn.execute(
                """SELECT role,content FROM studio_messages
                   WHERE conversation_id=? AND id<>? AND status='completed'
                   ORDER BY rowid DESC LIMIT 20""",
                (conversation_id, user_message_id),
            ).fetchall()
        history = [{"role": row["role"], "content": row["content"]}
                   for row in reversed(previous_rows)]
        try:
            answer = await run_conversation_agent(
                project_name=project.get("name", "Appam project"),
                message=payload.message, history=history)
        except AIConfigurationError as exc:
            return fail(503, str(exc))
        except AIProviderError as exc:
            return fail(503, str(exc))
        except AgentOutputError as exc:
            return fail(502, str(exc))
        except Exception:
            return fail(502, "Studio conversation failed unexpectedly.")
        assistant_message = answer["message"]
        completed_at = now_ts()
        await publish_usage_records(
            {"usage_records": answer.get("usage_records", [])},
            user["id"], project_id, conversation_id)
        with db() as conn:
            conn.execute("UPDATE studio_messages SET status='completed' WHERE id=?",
                         (user_message_id,))
            conn.execute(
                """INSERT INTO studio_messages(
                    id,conversation_id,owner_id,role,content,status,metadata_json,created_at
                ) VALUES(?,?,?,'assistant',?,'completed',?,?)""",
                (str(uuid.uuid4()), conversation_id, user["id"], assistant_message,
                 json.dumps({"provider_model": answer.get("provider_model")}, ensure_ascii=False),
                 completed_at),
            )
            conn.execute("UPDATE studio_conversations SET updated_at=? WHERE id=?",
                         (completed_at, conversation_id))
        return {"project_id": project_id, "conversation_id": conversation_id,
                "mode": "chat", "applied": False,
                "assistant_message": assistant_message,
                "provider_model": answer.get("provider_model")}

    def fail(status_code: int, detail: str):
        failed_at = now_ts()
        with db() as conn:
            conn.execute("UPDATE studio_messages SET status='failed' WHERE id=?",
                         (user_message_id,))
            conn.execute(
                """INSERT INTO studio_messages(
                    id,conversation_id,owner_id,role,content,status,created_at
                ) VALUES(?,?,?,'assistant',?,'failed',?)""",
                (str(uuid.uuid4()), conversation_id, user["id"], detail, failed_at),
            )
            conn.execute("UPDATE studio_conversations SET updated_at=? WHERE id=?",
                         (failed_at, conversation_id))
        raise HTTPException(status_code, detail)

    try:
        versions_response = await projects.get(
            f"/v1/projects/{project_id}/versions",
            headers={"Authorization": authorization or ""}, params={"limit": 1})
    except httpx.HTTPError:
        return fail(503, "Workspace version service is unavailable.")
    if versions_response.status_code != 200:
        return fail(503 if versions_response.status_code >= 500 else 502,
                    "Could not load the current workspace version.")
    versions = versions_response.json().get("items", [])
    if not versions:
        return fail(409, "The project has no generated workspace yet. Create its first project from the idea flow.")
    version_id = versions[0].get("id")
    try:
        snapshot_response = await projects.get(
            f"/v1/projects/{project_id}/versions/{version_id}",
            headers={"Authorization": authorization or ""})
    except httpx.HTTPError:
        return fail(503, "Workspace snapshot service is unavailable.")
    if snapshot_response.status_code != 200:
        return fail(502, "Could not load the current workspace snapshot.")
    snapshot = snapshot_response.json().get("version", {}).get("files", {})
    if not isinstance(snapshot, dict) or not snapshot:
        return fail(409, "The current workspace is empty; there are no source files for AI to edit.")
    if len(snapshot) > 100:
        return fail(413, "The current workspace is too large for a single AI edit request.")
    with db() as conn:
        previous_rows = conn.execute(
            """SELECT role,content FROM studio_messages
               WHERE conversation_id=? AND id<>? AND status='completed'
               ORDER BY rowid DESC LIMIT 20""",
            (conversation_id, user_message_id),
        ).fetchall()
    conversation_history = [
        {"role": row["role"], "content": row["content"][:4000]}
        for row in reversed(previous_rows)
    ]
    context_files = []
    for path, item in snapshot.items():
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            return fail(502, "The current workspace contains an unreadable source file.")
        if workspace_file_contains_secret(path, item["content"]):
            return fail(422, "Workspace contains a likely credential or private-key file. Move secrets to server-side environment configuration before using Studio AI.")
        context_files.append({"path": path, "content": item["content"],
                              "content_type": item.get("content_type", "text/plain")})
    context_bytes = len(json.dumps(context_files, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if context_bytes > STUDIO_MAX_CONTEXT_BYTES:
        return fail(413, "Workspace source exceeds the Studio AI context limit. Reduce the project context and retry.")

    instruction = ("Modify the existing Android project, preserving unrelated behavior. "
        "Return the COMPLETE updated file manifest, not snippets or a patch. Use existing files as source of truth.\n\n"
        f"Project: {project.get('name', 'Appam project')}\n"
        f"Original description: {project.get('description', '')}\n"
        f"User change request: {payload.message}")
    try:
        pipeline = await run_agent_pipeline(
            project_name=project.get("name", "Appam project"),
            idea=instruction, selected_agents=["developer", "qa"], phase="execution",
            prior_outputs={"studio_context": {"existing_files": context_files,
                "current_version_id": version_id, "requested_change": payload.message,
                "conversation_history": conversation_history}})
    except AIConfigurationError as exc:
        return fail(503, str(exc))
    except AIProviderError as exc:
        return fail(503, str(exc))
    except AgentOutputError as exc:
        return fail(502, str(exc))
    except Exception:
        return fail(502, "AI processing failed unexpectedly. The previous Workspace version is unchanged.")

    files = pipeline.get("files", [])
    if not files:
        return fail(502, "Developer Agent returned no project files.")
    if any(not isinstance(item, dict) or not isinstance(item.get("path"), str)
           or not isinstance(item.get("content"), str)
           or workspace_file_contains_secret(item["path"], item["content"]) for item in files):
        return fail(502, "Developer Agent output contains a likely credential or private key; no files were saved.")
    if pipeline.get("agent_results", {}).get("qa", {}).get("approved") is not True:
        return fail(502, "QA Agent did not approve the generated workspace changes.")

    batch_id = "studio-" + str(uuid.uuid4())
    await publish_usage_records(pipeline, user["id"], project_id, batch_id)
    try:
        response = await projects.put(
            f"/v1/projects/{project_id}/workspace/batch",
            headers={"Authorization": authorization or ""},
            json={"batch_id": batch_id, "message": "Studio AI: " + payload.message[:160],
                  "expected_version_id": version_id, "files": files})
    except httpx.HTTPError:
        return fail(503, "Workspace service is unavailable; retry the AI edit.")
    if response.status_code == 401:
        return fail(401, "Workspace service rejected authentication.")
    if response.status_code == 404:
        return fail(404, "Project not found.")
    if response.status_code == 409:
        return fail(409, "Workspace changed while AI was working; no stale files were saved. Reload the latest version and retry.")
    if response.status_code in (413, 422):
        return fail(response.status_code, "Workspace service rejected the generated files because a configured workspace limit or validation rule was exceeded.")
    if response.status_code >= 500:
        return fail(503, "Workspace service failed to save AI changes.")
    if response.status_code not in (200, 201):
        return fail(502, "Workspace service rejected the AI file batch.")

    assistant_message = (
        "تغییرات توسط Developer تولید و QA تأیید شدند و در Workspace ذخیره شدند. "
        f"تعداد فایل‌های همگام‌شده: {len(files)}"
    )
    completed_at = now_ts()
    with db() as conn:
        conn.execute("UPDATE studio_messages SET status='completed' WHERE id=?",
                     (user_message_id,))
        conn.execute(
            """INSERT INTO studio_messages(
                id,conversation_id,owner_id,role,content,status,metadata_json,created_at
            ) VALUES(?,?,?,'assistant',?,'completed',?,?)""",
            (str(uuid.uuid4()), conversation_id, user["id"], assistant_message,
             json.dumps({"provider_model": pipeline.get("provider_model"),
                         "version_id": response.json().get("version", {}).get("id"),
                         "files": len(files)}, ensure_ascii=False), completed_at),
        )
        conn.execute("UPDATE studio_conversations SET updated_at=? WHERE id=?",
                     (completed_at, conversation_id))
    return {"project_id": project_id, "conversation_id": conversation_id,
        "mode": "edit", "applied": True, "version": response.json().get("version"),
        "files": len(files), "provider_model": pipeline.get("provider_model"),
        "agent_results": pipeline.get("agent_results", {}),
        "assistant_message": assistant_message,
        "message": "AI changes generated, QA-approved and saved to the workspace."}

@app.post("/v1/plans",status_code=status.HTTP_201_CREATED)
async def create_plan(payload:PlanRequest, authorization:str|None=Header(default=None),
                      user:dict=Depends(current_user),
                      projects:httpx.AsyncClient=Depends(get_projects_client)):
    unknown=sorted(set(payload.selected_agents)-AGENTS)
    if unknown: raise HTTPException(422,f"Unknown agents: {', '.join(unknown)}")
    if "product" not in payload.selected_agents or "developer" not in payload.selected_agents:
        raise HTTPException(422,"Product and Developer agents are required.")
    project=await require_owned_project(projects,payload.project_id,authorization)
    try:
        pipeline=await run_agent_pipeline(project_name=project["name"],idea=payload.idea,
          selected_agents=payload.selected_agents,model_hint=payload.model,phase="planning")
    except AIConfigurationError as exc:
        raise HTTPException(503,str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(503,str(exc)) from exc
    except AgentOutputError as exc:
        raise HTTPException(502,str(exc)) from exc
    files=pipeline["files"]
    plan_id,timestamp=str(uuid.uuid4()),now_ts()
    await publish_usage_records(pipeline, user["id"], payload.project_id, plan_id)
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
          "summary":str(pipeline["agent_results"]["product"]["summary"])[:2000],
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
        if row["state"]=="applied":
            return {"plan":plan_view(row)}
        if row["state"]=="executing":
            raise HTTPException(409,"Agent execution is already in progress.")
        if row["state"] not in ("awaiting_approval","approved","applying"):
            raise HTTPException(409,f"Plan cannot be approved from state {row['state']}.")
        needs_execution = row["state"] != "applying"
        if needs_execution:
            conn.execute("UPDATE plans SET state='executing',updated_at=? WHERE id=?",
                         (now_ts(),plan_id))
        project_id=row["project_id"]
        files=json.loads(row["files_json"])
        revision=row["revision"]
        prior_outputs=json.loads(row["agent_results_json"])
        selected=json.loads(row["selected_agents_json"])

    if needs_execution:
        try:
            pipeline=await run_agent_pipeline(project_name=row["project_name"],idea=row["idea"],
              selected_agents=selected,prior_outputs=prior_outputs,phase="execution")
        except AIConfigurationError as exc:
            with db() as conn:
                conn.execute("UPDATE plans SET state='approved' WHERE id=? AND owner_id=? AND state='executing'",
                             (plan_id,user["id"]))
            raise HTTPException(503,str(exc)) from exc
        except AIProviderError as exc:
            with db() as conn:
                conn.execute("UPDATE plans SET state='approved' WHERE id=? AND owner_id=? AND state='executing'",
                             (plan_id,user["id"]))
            raise HTTPException(503,str(exc)) from exc
        except AgentOutputError as exc:
            with db() as conn:
                conn.execute("UPDATE plans SET state='approved' WHERE id=? AND owner_id=? AND state='executing'",
                             (plan_id,user["id"]))
            raise HTTPException(502,str(exc)) from exc
        await publish_usage_records(pipeline, user["id"], project_id, plan_id)
        merged_outputs={**prior_outputs,**pipeline["agent_results"]}
        merged_outputs["_models"]={**prior_outputs.get("_models",{}),**pipeline["agent_results"].get("_models",{})}
        model_values=list(dict.fromkeys(merged_outputs["_models"].values()))
        model_summary=model_values[0] if len(model_values)==1 else "; ".join(
            f"{role}:{model}" for role,model in merged_outputs["_models"].items())
        with db() as conn:
            updated=conn.execute("""UPDATE plans SET files_json=?,agent_results_json=?,provider_model=?,
              state='applying',updated_at=? WHERE id=? AND owner_id=? AND state='executing'""",
              (json.dumps(pipeline["files"],ensure_ascii=False),
               json.dumps(merged_outputs,ensure_ascii=False),model_summary,
               now_ts(),plan_id,user["id"]))
            if updated.rowcount != 1:
                raise HTTPException(409,"Plan state changed during agent execution.")
            files=pipeline["files"]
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
        conn.execute("UPDATE plans SET state='generating_revision',updated_at=? WHERE id=?",
                     (now_ts(),plan_id))
    try:
        pipeline=await run_agent_pipeline(project_name=project_name,idea=idea,
          selected_agents=selected,feedback=payload.feedback,phase="planning")
    except AIConfigurationError as exc:
        with db() as conn:
            conn.execute("UPDATE plans SET state='awaiting_approval' WHERE id=? AND owner_id=? AND state='generating_revision'",(plan_id,user["id"]))
        raise HTTPException(503,str(exc)) from exc
    except AIProviderError as exc:
        with db() as conn:
            conn.execute("UPDATE plans SET state='awaiting_approval' WHERE id=? AND owner_id=? AND state='generating_revision'",(plan_id,user["id"]))
        raise HTTPException(503,str(exc)) from exc
    except AgentOutputError as exc:
        with db() as conn:
            conn.execute("UPDATE plans SET state='awaiting_approval' WHERE id=? AND owner_id=? AND state='generating_revision'",(plan_id,user["id"]))
        raise HTTPException(502,str(exc)) from exc
    await publish_usage_records(pipeline, user["id"], row["project_id"], plan_id)
    with db() as conn:
        updated=conn.execute("""UPDATE plans SET feedback=?,files_json='[]',agent_results_json=?,provider_model=?,
          state='awaiting_approval',revision=revision+1,updated_at=? WHERE id=? AND owner_id=? AND state='generating_revision'""",
          (payload.feedback,json.dumps(pipeline["agent_results"],ensure_ascii=False),pipeline["provider_model"],
           now_ts(),plan_id,user["id"]))
        if updated.rowcount != 1:
            raise HTTPException(409,"Plan changed while the revision was being generated.")
        return {"plan":plan_view(owned_plan(conn,plan_id,user["id"]))}
