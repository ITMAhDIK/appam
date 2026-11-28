"""Appam Preview Engine.

Builds an owner-scoped, read-only browser preview from an immutable Project
Workspace snapshot. The renderer accepts a small JSON UI contract and never
executes project-supplied HTML, JavaScript, CSS, or Gradle code.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import AsyncGenerator, Generator, Literal

import httpx
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.cors import CORSMiddleware

from renderer import PreviewManifestError, build_preview_manifest, render_document

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("PREVIEW_DATABASE_PATH", "/data/previews.sqlite3")
PROJECTS_URL = os.getenv("PROJECTS_URL", "http://projects:8003").rstrip("/")
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
SESSION_TTL_SECONDS = int(os.getenv("PREVIEW_SESSION_TTL_SECONDS", "1800"))
MAX_ACTIVE_SESSIONS_PER_USER = int(os.getenv("PREVIEW_MAX_ACTIVE_PER_USER", "3"))
POLL_INTERVAL_SECONDS = max(1, min(15, int(os.getenv("PREVIEW_POLL_INTERVAL_SECONDS", "2"))))
MAX_SESSION_EVENTS_SECONDS = max(30, min(1800, int(os.getenv("PREVIEW_MAX_EVENT_SECONDS", "1800"))))

if APP_ENV == "production" and len(JWT_SECRET) < 32:
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

app = FastAPI(title="Appam Preview Engine", version=SERVICE_VERSION)
origins = [item.strip() for item in os.getenv("PREVIEW_ALLOWED_ORIGINS", "*" if APP_ENV != "production" else "").split(",") if item.strip()]
if origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "If-None-Match"],
    )


def now_ts() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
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
        CREATE TABLE IF NOT EXISTS preview_sessions (
          id TEXT PRIMARY KEY,
          owner_id TEXT NOT NULL,
          project_id TEXT NOT NULL,
          project_name TEXT NOT NULL,
          project_version_id TEXT NOT NULL,
          device TEXT NOT NULL,
          revision INTEGER NOT NULL DEFAULT 1,
          status TEXT NOT NULL,
          preview_json TEXT NOT NULL,
          source_sha256 TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL,
          closed_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_preview_owner_active
          ON preview_sessions(owner_id,status,expires_at);
        CREATE INDEX IF NOT EXISTS idx_preview_project_updated
          ON preview_sessions(project_id,updated_at DESC);
        """)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app.router.lifespan_context = lifespan


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    try:
        claims = jwt.decode(
            authorization[7:].strip(),
            JWT_SECRET,
            algorithms=["HS256"],
            issuer="appam-identity",
        )
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Invalid access claims")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Access token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid access token.")
    return {"id": claims["sub"]}


async def get_projects_client() -> AsyncGenerator[httpx.AsyncClient, None]:
    async with httpx.AsyncClient(base_url=PROJECTS_URL, timeout=15.0) as client:
        yield client


class CreatePreviewRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=80)
    project_version_id: str | None = Field(default=None, min_length=1, max_length=80)
    device: Literal["phone", "tablet"] = "phone"

    @field_validator("project_id", "project_version_id")
    @classmethod
    def validate_identifier(cls, value: str | None) -> str | None:
        if value is not None and not all(c.isalnum() or c in "_-" for c in value):
            raise ValueError("Project identifiers contain unsupported characters.")
        return value


def map_project_error(status_code: int) -> None:
    if status_code == 404:
        raise HTTPException(status_code=404, detail="Project or project version not found.")
    if status_code in (401, 403):
        raise HTTPException(status_code=401, detail="Project service rejected authentication.")
    if status_code >= 500:
        raise HTTPException(status_code=503, detail="Project service is temporarily unavailable.")
    raise HTTPException(status_code=502, detail="Unexpected Project service response.")


async def fetch_project_snapshot(
    projects: httpx.AsyncClient,
    project_id: str,
    authorization: str,
    version_id: str | None = None,
) -> tuple[dict, dict]:
    try:
        project_response = await projects.get(
            f"/v1/projects/{project_id}",
            headers={"Authorization": authorization},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Project service is unavailable.") from exc
    if project_response.status_code != 200:
        map_project_error(project_response.status_code)
    try:
        project_payload = project_response.json()
        project = project_payload["project"]
        latest_version = project_payload.get("latest_version") or project.get("latest_version")
        selected_version = version_id or (latest_version or {}).get("id")
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Project service returned invalid project metadata.") from exc
    if not selected_version:
        raise HTTPException(status_code=404, detail="Project has no available workspace version.")
    try:
        version_response = await projects.get(
            f"/v1/projects/{project_id}/versions/{selected_version}",
            headers={"Authorization": authorization},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Project service is unavailable.") from exc
    if version_response.status_code != 200:
        map_project_error(version_response.status_code)
    try:
        version = version_response.json()["version"]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Project service returned an invalid project version.") from exc
    if version.get("project_id") != project_id or version.get("id") != selected_version:
        raise HTTPException(status_code=502, detail="Project version identity did not match the request.")
    if not isinstance(version.get("files"), dict):
        raise HTTPException(status_code=502, detail="Project version has an invalid workspace snapshot.")
    return project, version


def source_digest(files: dict) -> str:
    payload = json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_session(conn: sqlite3.Connection, session_id: str, owner_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM preview_sessions WHERE id=? AND owner_id=?",
        (session_id, owner_id),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Preview session not found.")
    if row["status"] != "active":
        raise HTTPException(status_code=410, detail="Preview session is closed.")
    if row["expires_at"] <= now_ts():
        conn.execute(
            "UPDATE preview_sessions SET status='expired',closed_at=?,updated_at=? WHERE id=? AND status='active'",
            (now_ts(), now_ts(), session_id),
        )
        raise HTTPException(status_code=410, detail="Preview session has expired.")
    return row


def session_view(row: sqlite3.Row) -> dict:
    manifest = json.loads(row["preview_json"])
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "project_name": row["project_name"],
        "project_version_id": row["project_version_id"],
        "device": row["device"],
        "revision": row["revision"],
        "status": row["status"],
        "screen_count": len(manifest["screens"]),
        "source_sha256": row["source_sha256"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "expires_at": row["expires_at"],
        "document_url": f"/v1/previews/{row['id']}/document",
        "events_url": f"/v1/previews/{row['id']}/events",
        "preview_mode": "design",
        "runtime_capabilities": {"design_preview": True, "android_emulator": False, "apk_execution": False, "screen_stream": False, "touch_input": False},
        "runtime_note": "Design preview only. No Android Emulator runtime is deployed.",
    }


async def latest_snapshot(
    row: sqlite3.Row,
    owner_id: str,
    authorization: str,
    projects: httpx.AsyncClient,
) -> tuple[dict, dict]:
    project, version = await fetch_project_snapshot(projects, row["project_id"], authorization)
    return project, version


async def sync_session(
    session_id: str,
    owner_id: str,
    authorization: str,
    projects: httpx.AsyncClient,
) -> tuple[sqlite3.Row, bool]:
    with db() as conn:
        row = get_session(conn, session_id, owner_id)
        project_id = row["project_id"]
        previous_version = row["project_version_id"]
        previous_revision = row["revision"]
    project, version = await fetch_project_snapshot(projects, project_id, authorization)
    if version["id"] == previous_version:
        with db() as conn:
            return get_session(conn, session_id, owner_id), False
    try:
        manifest = build_preview_manifest(version["files"], project.get("name", "Appam project"))
    except PreviewManifestError as exc:
        raise HTTPException(status_code=422, detail=f"Latest workspace cannot be previewed: {exc}") from exc
    digest = source_digest(version["files"])
    with db() as conn:
        current = get_session(conn, session_id, owner_id)
        if current["project_version_id"] != previous_version:
            # Another poll already advanced the session; use its newer revision.
            return current, current["revision"] > previous_revision
        conn.execute(
            """UPDATE preview_sessions
               SET project_name=?,project_version_id=?,preview_json=?,source_sha256=?,
                   revision=revision+1,updated_at=?
               WHERE id=? AND owner_id=? AND status='active'""",
            (project.get("name", current["project_name"]), version["id"],
             json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
             digest, now_ts(), session_id, owner_id),
        )
        return get_session(conn, session_id, owner_id), True


@app.get("/health")
async def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"service": "preview", "status": "ok", "version": SERVICE_VERSION}



@app.get("/v1/runtime/capabilities")
async def runtime_capabilities():
    """Report runtime features actually deployed by the Preview service."""
    return {
        "design_preview": True,
        "android_emulator": False,
        "apk_execution": False,
        "screen_stream": False,
        "touch_input": False,
        "status": "design_only",
        "message": (
            "Android Emulator runtime is not deployed. The current Preview Engine "
            "renders appam.preview.json and does not execute APK files."
        ),
    }


@app.post("/v1/previews", status_code=201)
async def create_preview(
    payload: CreatePreviewRequest,
    authorization: str | None = Header(default=None),
    user: dict = Depends(current_user),
    projects: httpx.AsyncClient = Depends(get_projects_client),
):
    project, version = await fetch_project_snapshot(
        projects, payload.project_id, authorization or "", payload.project_version_id
    )
    try:
        manifest = build_preview_manifest(version["files"], project.get("name", "Appam project"))
    except PreviewManifestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    timestamp = now_ts()
    session_id = str(uuid.uuid4())
    with db() as conn:
        conn.execute("DELETE FROM preview_sessions WHERE expires_at<=? OR status!='active'", (timestamp,))
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM preview_sessions WHERE owner_id=? AND status='active' AND expires_at>?",
            (user["id"], timestamp),
        ).fetchone()["n"]
        if active >= MAX_ACTIVE_SESSIONS_PER_USER:
            raise HTTPException(status_code=429, detail="Active preview session limit reached.")
        conn.execute(
            """INSERT INTO preview_sessions
               (id,owner_id,project_id,project_name,project_version_id,device,revision,status,
                preview_json,source_sha256,created_at,updated_at,expires_at)
               VALUES(?,?,?,?,?,?,1,'active',?,?,?,?,?)""",
            (session_id, user["id"], payload.project_id, project.get("name", "Appam project"),
             version["id"], payload.device,
             json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
             source_digest(version["files"]), timestamp, timestamp, timestamp + SESSION_TTL_SECONDS),
        )
        row = conn.execute("SELECT * FROM preview_sessions WHERE id=?", (session_id,)).fetchone()
        return {"session": session_view(row)}


@app.get("/v1/previews")
async def list_previews(user: dict = Depends(current_user), limit: int = Query(default=20, ge=1, le=50)):
    with db() as conn:
        rows = conn.execute(
            """SELECT * FROM preview_sessions WHERE owner_id=? AND status='active' AND expires_at>?
               ORDER BY updated_at DESC LIMIT ?""",
            (user["id"], now_ts(), limit),
        ).fetchall()
        return {"items": [session_view(row) for row in rows]}


@app.get("/v1/previews/{session_id}")
async def get_preview(session_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        return {"session": session_view(get_session(conn, session_id, user["id"]))}


@app.get("/v1/previews/{session_id}/document")
async def preview_document(
    session_id: str,
    device: Literal["phone", "tablet"] | None = None,
    user: dict = Depends(current_user),
):
    with db() as conn:
        row = get_session(conn, session_id, user["id"])
        manifest = json.loads(row["preview_json"])
        selected_device = device or row["device"]
    html = render_document(manifest, selected_device)
    etag = hashlib.sha256(html.encode("utf-8")).hexdigest()
    return HTMLResponse(
        html,
        headers={
            "ETag": f'"{etag}"',
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src 'none'; connect-src 'none'; script-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
        },
    )


@app.post("/v1/previews/{session_id}/refresh")
async def refresh_preview(
    session_id: str,
    authorization: str | None = Header(default=None),
    user: dict = Depends(current_user),
    projects: httpx.AsyncClient = Depends(get_projects_client),
):
    row, changed = await sync_session(session_id, user["id"], authorization or "", projects)
    return {"session": session_view(row), "changed": changed}


@app.get("/v1/previews/{session_id}/events")
async def preview_events(
    session_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    user: dict = Depends(current_user),
    projects: httpx.AsyncClient = Depends(get_projects_client),
):
    with db() as conn:
        initial = get_session(conn, session_id, user["id"])
        initial_view = session_view(initial)

    async def event_stream():
        started = time.monotonic()
        last_revision = initial["revision"]
        yield f"event: ready\ndata: {json.dumps(initial_view, ensure_ascii=False)}\n\n"
        while time.monotonic() - started < MAX_SESSION_EVENTS_SECONDS:
            if await request.is_disconnected():
                break
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            try:
                with db() as conn:
                    current = get_session(conn, session_id, user["id"])
                current, changed = await sync_session(
                    session_id, user["id"], authorization or "", projects
                )
                if changed or current["revision"] != last_revision:
                    last_revision = current["revision"]
                    yield f"event: update\ndata: {json.dumps(session_view(current), ensure_ascii=False)}\n\n"
                else:
                    yield ": keep-alive\n\n"
            except HTTPException as exc:
                payload = {"status": exc.status_code, "detail": exc.detail}
                yield f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                break
        yield "event: end\ndata: {}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.delete("/v1/previews/{session_id}")
async def close_preview(session_id: str, user: dict = Depends(current_user)):
    timestamp = now_ts()
    with db() as conn:
        row = conn.execute(
            "SELECT id,status FROM preview_sessions WHERE id=? AND owner_id=?",
            (session_id, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Preview session not found.")
        if row["status"] == "active":
            conn.execute(
                "UPDATE preview_sessions SET status='closed',closed_at=?,updated_at=? WHERE id=? AND owner_id=?",
                (timestamp, timestamp, session_id, user["id"]),
            )
    return {"id": session_id, "status": "closed"}
