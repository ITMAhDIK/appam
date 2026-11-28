"""Appam Project & Workspace Service.

Owns project metadata, workspace files and immutable project snapshots.
SQLite is a single-instance development adapter; use PostgreSQL/object storage
before horizontal production deployment.
"""
from __future__ import annotations

import json
import hmac
import hashlib
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import Generator

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("PROJECTS_DATABASE_PATH", "/data/projects.sqlite3")
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
JWT_ALGORITHM = "HS256"
MAX_FILE_BYTES = int(os.getenv("PROJECTS_MAX_FILE_BYTES", str(1024 * 1024)))
MAX_SNAPSHOT_BYTES = int(os.getenv("PROJECTS_MAX_SNAPSHOT_BYTES", str(10 * 1024 * 1024)))
MAX_FILES_PER_PROJECT = int(os.getenv("PROJECTS_MAX_FILES", "500"))
ADMIN_INTERNAL_TOKEN = os.getenv("ADMIN_INTERNAL_TOKEN", "")
if APP_ENV == "production" and (len(ADMIN_INTERNAL_TOKEN) < 32 or any(marker in ADMIN_INTERNAL_TOKEN.lower() for marker in ("local-", "replace-with", "change-this", "example-secret"))):
    raise RuntimeError("ADMIN_INTERNAL_TOKEN must contain at least 32 characters in production.")
if not ADMIN_INTERNAL_TOKEN:
    ADMIN_INTERNAL_TOKEN = "local-admin-internal-token-change-before-production"

if APP_ENV == "production" and (len(JWT_SECRET) < 32 or any(marker in JWT_SECRET.lower() for marker in ("replace-with", "change-this", "local-development", "example-secret"))):
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

app = FastAPI(title="Appam Project & Workspace Service", version=SERVICE_VERSION)


def now_ts() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    import pathlib
    path = pathlib.Path(DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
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
        CREATE TABLE IF NOT EXISTS projects (
          id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL,
          created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_projects_owner_updated
          ON projects(owner_id, updated_at DESC);
        CREATE TABLE IF NOT EXISTS project_files (
          project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
          path TEXT NOT NULL, content TEXT NOT NULL, content_type TEXT NOT NULL,
          size_bytes INTEGER NOT NULL, updated_at INTEGER NOT NULL,
          PRIMARY KEY(project_id, path)
        );
        CREATE TABLE IF NOT EXISTS project_versions (
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
          sequence INTEGER NOT NULL, message TEXT NOT NULL,
          snapshot_json TEXT NOT NULL, file_count INTEGER NOT NULL,
          total_bytes INTEGER NOT NULL, created_at INTEGER NOT NULL,
          UNIQUE(project_id, sequence)
        );
        CREATE INDEX IF NOT EXISTS idx_versions_project_sequence
          ON project_versions(project_id, sequence DESC);
        CREATE TABLE IF NOT EXISTS workspace_batches (
          project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
          batch_id TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT NOT NULL,
          created_at INTEGER NOT NULL, PRIMARY KEY(project_id, batch_id)
        );
        """)


@app.on_event("startup")
def startup() -> None:
    init_db()


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization[7:].strip()
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM], issuer="appam-identity")
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Wrong token type or subject")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Access token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid access token.")
    return {"id": claims["sub"], "roles": claims.get("roles", [])}


class ProjectCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    platform: str = Field(default="android-kotlin", pattern=r"^(android-kotlin|android-java)$")


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class FileWrite(BaseModel):
    content: str = Field(max_length=MAX_FILE_BYTES)
    content_type: str = Field(default="text/plain", min_length=1, max_length=120)


class CheckpointCreate(BaseModel):
    message: str = Field(default="Manual checkpoint", min_length=1, max_length=200)


def validate_path(raw_path: str) -> str:
    if not raw_path or len(raw_path) > 240 or "\x00" in raw_path or "\\" in raw_path:
        raise HTTPException(status_code=400, detail="Invalid workspace file path.")
    path = PurePosixPath(raw_path)
    parts = raw_path.split("/")
    if path.is_absolute() or any(part in ("", ".", "..") for part in parts):
        raise HTTPException(status_code=400, detail="Path traversal and empty path segments are not allowed.")
    if len(parts) > 20 or any(len(part) > 100 or part.startswith("~") for part in parts):
        raise HTTPException(status_code=400, detail="Workspace path exceeds allowed limits.")
    if any(ord(ch) < 32 for ch in raw_path):
        raise HTTPException(status_code=400, detail="Control characters are not allowed in paths.")
    return path.as_posix()


def owned_project(conn: sqlite3.Connection, project_id: str, owner_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE id=? AND owner_id=?",
                       (project_id, owner_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Project not found.")
    return row


def project_dict(row: sqlite3.Row) -> dict:
    return {**dict(row)}


def make_snapshot(conn: sqlite3.Connection, project_id: str) -> tuple[str, int, int]:
    rows = conn.execute(
        "SELECT path,content,content_type,size_bytes FROM project_files WHERE project_id=? ORDER BY path",
        (project_id,),
    ).fetchall()
    snapshot = {r["path"]: {"content": r["content"], "content_type": r["content_type"],
                            "size_bytes": r["size_bytes"]} for r in rows}
    encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    total = sum(r["size_bytes"] for r in rows)
    if len(encoded.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        raise HTTPException(status_code=413, detail="Workspace snapshot exceeds the configured size limit.")
    return encoded, len(rows), total


def create_version(conn: sqlite3.Connection, project_id: str, message: str) -> dict:
    snapshot, file_count, total_bytes = make_snapshot(conn, project_id)
    sequence = conn.execute(
        "SELECT COALESCE(MAX(sequence),0)+1 AS next FROM project_versions WHERE project_id=?",
        (project_id,),
    ).fetchone()["next"]
    version_id = str(uuid.uuid4())
    created_at = now_ts()
    conn.execute(
        """INSERT INTO project_versions
           (id,project_id,sequence,message,snapshot_json,file_count,total_bytes,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (version_id, project_id, sequence, message, snapshot, file_count, total_bytes, created_at),
    )
    return {"id": version_id, "project_id": project_id, "sequence": sequence,
            "message": message, "file_count": file_count, "total_bytes": total_bytes,
            "created_at": created_at}


@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"service": "projects", "status": "ok", "version": SERVICE_VERSION}


@app.post("/v1/projects", status_code=status.HTTP_201_CREATED)
def create_project(payload: ProjectCreate, user: dict = Depends(current_user)):
    project_id, timestamp = str(uuid.uuid4()), now_ts()
    with db() as conn:
        conn.execute(
            """INSERT INTO projects(id,owner_id,name,description,platform,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)""",
            (project_id, user["id"], payload.name, payload.description, payload.platform,
             timestamp, timestamp),
        )
        version = create_version(conn, project_id, "Project created")
        row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return {"project": project_dict(row), "initial_version": version}


@app.get("/v1/projects")
def list_projects(user: dict = Depends(current_user),
                  limit: int = Query(default=50, ge=1, le=100),
                  offset: int = Query(default=0, ge=0)):
    with db() as conn:
        rows = conn.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM project_files f WHERE f.project_id=p.id) AS file_count,
               (SELECT COUNT(*) FROM project_versions v WHERE v.project_id=p.id) AS version_count
               FROM projects p WHERE owner_id=? ORDER BY updated_at DESC LIMIT ? OFFSET ?""",
            (user["id"], limit, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) AS n FROM projects WHERE owner_id=?",
                             (user["id"],)).fetchone()["n"]
        return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@app.get("/v1/projects/{project_id}")
def get_project(project_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        row = owned_project(conn, project_id, user["id"])
        file_count = conn.execute("SELECT COUNT(*) AS n FROM project_files WHERE project_id=?",
                                  (project_id,)).fetchone()["n"]
        latest = conn.execute(
            "SELECT id,sequence,message,created_at FROM project_versions WHERE project_id=? ORDER BY sequence DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        return {"project": project_dict(row), "file_count": file_count,
                "latest_version": dict(latest) if latest else None}


@app.patch("/v1/projects/{project_id}")
def update_project(project_id: str, payload: ProjectUpdate, user: dict = Depends(current_user)):
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No project fields supplied.")
    if any(value is None for value in changes.values()):
        raise HTTPException(status_code=422, detail="Project fields cannot be null.")
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        assignments = ", ".join(f"{key}=?" for key in changes)
        conn.execute(f"UPDATE projects SET {assignments},updated_at=? WHERE id=?",
                     (*changes.values(), now_ts(), project_id))
        return {"project": project_dict(conn.execute("SELECT * FROM projects WHERE id=?",
                                                      (project_id,)).fetchone())}


@app.delete("/v1/projects/{project_id}", status_code=204)
def delete_project(project_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
    return Response(status_code=204)


@app.get("/v1/projects/{project_id}/files")
def list_files(project_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        rows = conn.execute(
            "SELECT path,content_type,size_bytes,updated_at FROM project_files WHERE project_id=? ORDER BY path",
            (project_id,),
        ).fetchall()
        return {"items": [dict(r) for r in rows], "total": len(rows)}


@app.put("/v1/projects/{project_id}/files/{file_path:path}")
def write_file(project_id: str, file_path: str, payload: FileWrite,
               user: dict = Depends(current_user)):
    path = validate_path(file_path)
    size = len(payload.content.encode("utf-8"))
    if size > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds the configured size limit.")
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        existing = conn.execute(
            "SELECT 1 FROM project_files WHERE project_id=? AND path=?", (project_id, path)
        ).fetchone()
        count = conn.execute("SELECT COUNT(*) AS n FROM project_files WHERE project_id=?",
                             (project_id,)).fetchone()["n"]
        if not existing and count >= MAX_FILES_PER_PROJECT:
            raise HTTPException(status_code=413, detail="Project file count limit reached.")
        conn.execute(
            """INSERT INTO project_files(project_id,path,content,content_type,size_bytes,updated_at)
               VALUES(?,?,?,?,?,?) ON CONFLICT(project_id,path) DO UPDATE SET
               content=excluded.content,content_type=excluded.content_type,
               size_bytes=excluded.size_bytes,updated_at=excluded.updated_at""",
            (project_id, path, payload.content, payload.content_type, size, now_ts()),
        )
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now_ts(), project_id))
        version = create_version(conn, project_id, f"Updated {path}")
        return {"path": path, "size_bytes": size, "version": version}


@app.get("/v1/projects/{project_id}/files/{file_path:path}")
def read_file(project_id: str, file_path: str, user: dict = Depends(current_user)):
    path = validate_path(file_path)
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        row = conn.execute(
            "SELECT path,content,content_type,size_bytes,updated_at FROM project_files WHERE project_id=? AND path=?",
            (project_id, path),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Workspace file not found.")
        return {"file": dict(row)}


@app.delete("/v1/projects/{project_id}/files/{file_path:path}")
def delete_file(project_id: str, file_path: str, user: dict = Depends(current_user)):
    path = validate_path(file_path)
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        result = conn.execute("DELETE FROM project_files WHERE project_id=? AND path=?",
                              (project_id, path))
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Workspace file not found.")
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now_ts(), project_id))
        version = create_version(conn, project_id, f"Deleted {path}")
        return {"deleted": path, "version": version}


@app.post("/v1/projects/{project_id}/versions", status_code=201)
def checkpoint(project_id: str, payload: CheckpointCreate,
               user: dict = Depends(current_user)):
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        return {"version": create_version(conn, project_id, payload.message)}


@app.get("/v1/projects/{project_id}/versions")
def list_versions(project_id: str, user: dict = Depends(current_user),
                  limit: int = Query(default=50, ge=1, le=100),
                  offset: int = Query(default=0, ge=0)):
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        rows = conn.execute(
            """SELECT id,project_id,sequence,message,file_count,total_bytes,created_at
               FROM project_versions WHERE project_id=? ORDER BY sequence DESC LIMIT ? OFFSET ?""",
            (project_id, limit, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) AS n FROM project_versions WHERE project_id=?",
                             (project_id,)).fetchone()["n"]
        return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@app.get("/v1/projects/{project_id}/versions/{version_id}")
def get_version(project_id: str, version_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        row = conn.execute(
            "SELECT * FROM project_versions WHERE project_id=? AND id=?",
            (project_id, version_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Project version not found.")
        version = dict(row)
        version["files"] = json.loads(version.pop("snapshot_json"))
        return {"version": version}


@app.post("/v1/projects/{project_id}/versions/{version_id}/restore")
def restore_version(project_id: str, version_id: str, user: dict = Depends(current_user)):
    with db() as conn:
        owned_project(conn, project_id, user["id"])
        source = conn.execute(
            "SELECT * FROM project_versions WHERE project_id=? AND id=?",
            (project_id, version_id),
        ).fetchone()
        if not source:
            raise HTTPException(status_code=404, detail="Project version not found.")
        snapshot = json.loads(source["snapshot_json"])
        conn.execute("DELETE FROM project_files WHERE project_id=?", (project_id,))
        timestamp = now_ts()
        for path, item in snapshot.items():
            safe_path = validate_path(path)
            conn.execute(
                """INSERT INTO project_files(project_id,path,content,content_type,size_bytes,updated_at)
                   VALUES(?,?,?,?,?,?)""",
                (project_id, safe_path, item["content"], item["content_type"],
                 item["size_bytes"], timestamp),
            )
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (timestamp, project_id))
        version = create_version(conn, project_id, f"Restored version {source['sequence']}")
        return {"restored_from": version_id, "version": version}


class BatchFile(BaseModel):
    path: str = Field(min_length=1, max_length=240)
    content: str
    content_type: str = Field(default="text/plain", min_length=1, max_length=120)


class WorkspaceBatch(BaseModel):
    batch_id: str = Field(min_length=1, max_length=100)
    message: str = Field(default="Agent workspace update", min_length=1, max_length=200)
    files: list[BatchFile] = Field(min_length=1, max_length=100)
    # Optional compare-and-swap guard for AI edits based on an immutable snapshot.
    expected_version_id: str | None = Field(default=None, min_length=1, max_length=80)


@app.put("/v1/projects/{project_id}/workspace/batch")
def apply_workspace_batch(project_id: str, payload: WorkspaceBatch,
                          user: dict = Depends(current_user)):
    """Atomically apply an idempotent group of agent-generated file upserts."""
    normalized = []
    seen = set()
    total_bytes = 0
    for item in payload.files:
        path = validate_path(item.path)
        if path in seen:
            raise HTTPException(status_code=422, detail="A batch cannot contain duplicate file paths.")
        seen.add(path)
        size = len(item.content.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"File exceeds size limit: {path}")
        total_bytes += size
        normalized.append({"path": path, "content": item.content,
                           "content_type": item.content_type, "size_bytes": size})
    if total_bytes > MAX_SNAPSHOT_BYTES:
        raise HTTPException(status_code=413, detail="Batch content exceeds workspace snapshot limit.")
    request_hash = hashlib.sha256(json.dumps(
        {"message": payload.message, "files": normalized},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()

    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owned_project(conn, project_id, user["id"])
        previous = conn.execute(
            "SELECT request_hash,response_json FROM workspace_batches WHERE project_id=? AND batch_id=?",
            (project_id, payload.batch_id),
        ).fetchone()
        if previous:
            if previous["request_hash"] != request_hash:
                raise HTTPException(status_code=409, detail="Batch ID was already used with different content.")
            return json.loads(previous["response_json"])

        # Compare-and-swap prevents a stale AI snapshot from overwriting newer edits.
        if payload.expected_version_id is not None:
            latest = conn.execute(
                "SELECT id FROM project_versions WHERE project_id=? ORDER BY sequence DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            latest_id = latest["id"] if latest else None
            if latest_id != payload.expected_version_id:
                raise HTTPException(
                    status_code=409,
                    detail="Workspace changed while this update was being prepared. Reload the latest version and retry.",
                )

        current_count = conn.execute(
            "SELECT COUNT(*) AS n FROM project_files WHERE project_id=?", (project_id,)
        ).fetchone()["n"]
        existing_paths = {row["path"] for row in conn.execute(
            "SELECT path FROM project_files WHERE project_id=?", (project_id,)
        ).fetchall()}
        new_count = len([item for item in normalized if item["path"] not in existing_paths])
        if current_count + new_count > MAX_FILES_PER_PROJECT:
            raise HTTPException(status_code=413, detail="Project file count limit reached.")
        timestamp = now_ts()
        for item in normalized:
            conn.execute(
                """INSERT INTO project_files(project_id,path,content,content_type,size_bytes,updated_at)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(project_id,path) DO UPDATE SET
                   content=excluded.content,content_type=excluded.content_type,
                   size_bytes=excluded.size_bytes,updated_at=excluded.updated_at""",
                (project_id, item["path"], item["content"], item["content_type"],
                 item["size_bytes"], timestamp),
            )
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (timestamp, project_id))
        version = create_version(conn, project_id, payload.message)
        result = {"applied": True, "batch_id": payload.batch_id,
                  "file_count": len(normalized), "version": version}
        conn.execute(
            "INSERT INTO workspace_batches(project_id,batch_id,request_hash,response_json,created_at) VALUES(?,?,?,?,?)",
            (project_id, payload.batch_id, request_hash,
             json.dumps(result, ensure_ascii=False, separators=(",", ":")), timestamp),
        )
        return result


@app.get("/internal/admin/projects")
def admin_list_projects(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    token: str | None = Header(default=None, alias="X-Appam-Internal-Token"),
):
    """Cross-user project inventory; callable only by trusted platform services."""
    if not token or not hmac.compare_digest(token, ADMIN_INTERNAL_TOKEN):
        raise HTTPException(status_code=401, detail="Internal service authentication required.")
    with db() as conn:
        rows = conn.execute(
            """SELECT p.*,
               (SELECT COUNT(*) FROM project_files f WHERE f.project_id=p.id) AS file_count,
               (SELECT COUNT(*) FROM project_versions v WHERE v.project_id=p.id) AS version_count
               FROM projects p ORDER BY p.updated_at DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) AS n FROM projects").fetchone()["n"]
        return {"items": [dict(row) for row in rows], "total": total,
                "limit": limit, "offset": offset}
