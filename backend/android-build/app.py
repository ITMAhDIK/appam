"""Appam Android Build API.

Source code is fetched from the owner-scoped Project & Workspace snapshot API.
Untrusted Gradle code is executed only in short-lived Kubernetes Jobs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Generator, Literal

import httpx
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from kube_executor import (
    BuildExecutorError,
    ExecutorNotConfigured,
    KubernetesBuildExecutor,
)

SERVICE_VERSION = "1.0.0"
DATABASE_PATH = os.getenv("ANDROID_BUILD_DATABASE_PATH", "/data/android-builds.sqlite3")
DATA_ROOT = Path(os.getenv("ANDROID_BUILD_DATA_DIR", "/data/builds"))
PROJECTS_URL = os.getenv("PROJECTS_URL", "http://projects:8003").rstrip("/")
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
MAX_FILES = int(os.getenv("ANDROID_BUILD_MAX_FILES", "500"))
MAX_FILE_BYTES = int(os.getenv("ANDROID_BUILD_MAX_FILE_BYTES", str(1024 * 1024)))
MAX_SNAPSHOT_BYTES = int(os.getenv("ANDROID_BUILD_MAX_SNAPSHOT_BYTES", str(20 * 1024 * 1024)))
MAX_ACTIVE_BUILDS_PER_USER = int(os.getenv("ANDROID_BUILD_MAX_ACTIVE_PER_USER", "2"))
MAX_BUILDS_PER_DAY_PER_USER = int(os.getenv("ANDROID_BUILD_MAX_PER_DAY", "10"))
BUILD_TIMEOUT_SECONDS = int(os.getenv("ANDROID_BUILD_TIMEOUT_SECONDS", "1800"))

if APP_ENV == "production" and len(JWT_SECRET) < 32:
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

app = FastAPI(title="Appam Android Build Service", version=SERVICE_VERSION)
executor = KubernetesBuildExecutor()


def now_ts() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=20)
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
        CREATE TABLE IF NOT EXISTS android_builds (
          id TEXT PRIMARY KEY,
          owner_id TEXT NOT NULL,
          project_id TEXT NOT NULL,
          project_version_id TEXT NOT NULL,
          variant TEXT NOT NULL,
          state TEXT NOT NULL,
          job_name TEXT,
          artifact_name TEXT,
          artifact_sha256 TEXT,
          artifact_size INTEGER,
          error_message TEXT,
          created_at INTEGER NOT NULL,
          started_at INTEGER,
          finished_at INTEGER,
          updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_android_build_owner_created
          ON android_builds(owner_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_android_build_owner_state
          ON android_builds(owner_id, state);
        """)


@app.on_event("startup")
def startup() -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    init_db()


class BuildRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=80)
    project_version_id: str = Field(min_length=1, max_length=80)
    variant: Literal["debug"] = "debug"
    platform: Literal["android"] = "android"

    @field_validator("project_id", "project_version_id")
    @classmethod
    def safe_identifier(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
            raise ValueError("Project and version identifiers contain unsupported characters.")
        return value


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


def owned_build(build_id: str, owner_id: str) -> sqlite3.Row:
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM android_builds WHERE id=? AND owner_id=?",
            (build_id, owner_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Build not found.")
    return row


async def fetch_project_version(project_id: str, version_id: str, authorization: str) -> dict:
    try:
        async with httpx.AsyncClient(base_url=PROJECTS_URL, timeout=25.0) as client:
            response = await client.get(
                f"/v1/projects/{project_id}/versions/{version_id}",
                headers={"Authorization": authorization},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Project service is unavailable.") from exc
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="Project version not found.")
    if response.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="Project service rejected authentication.")
    if response.status_code >= 500:
        raise HTTPException(status_code=503, detail="Project service is temporarily unavailable.")
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="Unexpected Project service response.")
    try:
        version = response.json()["version"]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Project service returned an invalid version.") from exc
    if version.get("project_id") != project_id or version.get("id") != version_id:
        raise HTTPException(status_code=502, detail="Project version identity did not match the request.")
    return version


def validate_workspace_path(raw_path: str) -> PurePosixPath:
    if (
        not raw_path
        or len(raw_path) > 240
        or "\\" in raw_path
        or raw_path.startswith("/")
        or "\x00" in raw_path
        or re.match(r"^[A-Za-z]:", raw_path)
    ):
        raise HTTPException(status_code=422, detail="Workspace contains an unsafe file path.")
    if any(part in ("", ".", "..") for part in raw_path.split("/")):
        raise HTTPException(status_code=422, detail="Workspace contains an unsafe file path.")
    path = PurePosixPath(raw_path)
    if any(part in ("", ".", "..") for part in path.parts):
        raise HTTPException(status_code=422, detail="Workspace contains an unsafe file path.")
    if ".git" in path.parts or path.name == "local.properties":
        raise HTTPException(status_code=422, detail="Workspace contains a forbidden build input.")
    if path.suffix.lower() in {".jks", ".keystore", ".p12", ".pfx", ".pem", ".key"}:
        raise HTTPException(status_code=422, detail="Signing keys and private-key files cannot be uploaded to build workers.")
    if any(part.startswith(".env") for part in path.parts):
        raise HTTPException(status_code=422, detail="Environment files cannot be uploaded to build workers.")
    return path


def materialize_snapshot(build_id: str, files: object) -> Path:
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        raise HTTPException(status_code=422, detail="Project version has no valid source files or exceeds the file limit.")
    build_root = (DATA_ROOT / build_id).resolve()
    source_root = build_root / "source"
    output_root = build_root / "output"
    source_root.mkdir(parents=True, exist_ok=False)
    output_root.mkdir(parents=True, exist_ok=True)
    total_bytes = 0
    for raw_path, item in files.items():
        if not isinstance(raw_path, str) or not isinstance(item, dict) or not isinstance(item.get("content"), str):
            raise HTTPException(status_code=422, detail="Project snapshot contains an invalid file entry.")
        relative = validate_workspace_path(raw_path)
        content = item["content"]
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"Build input file is too large: {raw_path}")
        total_bytes += len(encoded)
        if total_bytes > MAX_SNAPSHOT_BYTES:
            raise HTTPException(status_code=413, detail="Project snapshot exceeds the build input limit.")
        target = (source_root / Path(*relative.parts)).resolve()
        if not target.is_relative_to(source_root.resolve()):
            raise HTTPException(status_code=422, detail="Workspace path escaped the source directory.")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as handle:
                handle.write(encoded)
        except FileExistsError as exc:
            raise HTTPException(status_code=422, detail="Project snapshot contains duplicate file paths.") from exc

    if not ((source_root / "settings.gradle").is_file() or (source_root / "settings.gradle.kts").is_file()):
        raise HTTPException(status_code=422, detail="Android project must include settings.gradle or settings.gradle.kts at its root.")
    if not any(source_root.rglob("build.gradle")) and not any(source_root.rglob("build.gradle.kts")):
        raise HTTPException(status_code=422, detail="Android project does not contain a Gradle build file.")
    return build_root


def build_view(row: sqlite3.Row) -> dict:
    view = {
        "id": row["id"],
        "project_id": row["project_id"],
        "project_version_id": row["project_version_id"],
        "variant": row["variant"],
        "status": row["state"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "artifact": None,
        "error": row["error_message"],
    }
    if row["state"] == "succeeded":
        view["artifact"] = {
            "name": row["artifact_name"],
            "size_bytes": row["artifact_size"],
            "sha256": row["artifact_sha256"],
            "download_url": f"/v1/builds/{row['id']}/artifact",
        }
    return view


def sync_build_status(row: sqlite3.Row) -> sqlite3.Row:
    if row["state"] in ("succeeded", "failed", "timed_out", "cancelled"):
        return row
    build_id = row["id"]
    artifact_path = DATA_ROOT / build_id / "output" / "app-debug.apk"
    try:
        observed = executor.inspect(row["job_name"])
    except (BuildExecutorError, ExecutorNotConfigured):
        return row

    state = observed.get("state", "running")
    if state == "not_found":
        if artifact_path.is_file() and artifact_path.stat().st_size > 0:
            state = "succeeded"
        else:
            state = "failed"
            observed["reason"] = "Build worker Job disappeared before an APK was recorded."
    started_at = row["started_at"] or (now_ts() if state in ("running", "succeeded", "failed", "timed_out") else None)
    finished_at = None
    artifact_name = None
    artifact_hash = None
    artifact_size = None
    error_message = None

    if state == "succeeded":
        if not artifact_path.is_file() or artifact_path.stat().st_size <= 0:
            state = "failed"
            error_message = "Build worker completed without producing a non-empty APK."
        else:
            artifact_name = "app-debug.apk"
            artifact_size = artifact_path.stat().st_size
            digest = hashlib.sha256()
            with artifact_path.open("rb") as artifact:
                for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
                    digest.update(chunk)
            artifact_hash = digest.hexdigest()
            if artifact_size > 200 * 1024 * 1024:
                state = "failed"
                artifact_name = None
                artifact_hash = None
                artifact_size = None
                error_message = "Generated APK exceeds the 200 MiB artifact limit."
    elif state in ("failed", "timed_out"):
        finished_at = now_ts()
        reason = observed.get("reason") or ("Build timed out." if state == "timed_out" else "Gradle build failed.")
        error_message = str(reason)[:500]
    if state in ("succeeded", "failed", "timed_out"):
        finished_at = finished_at or now_ts()

    with db() as conn:
        conn.execute(
            """UPDATE android_builds SET state=?,started_at=COALESCE(started_at,?),
               finished_at=?,artifact_name=?,artifact_sha256=?,artifact_size=?,error_message=?,updated_at=?
               WHERE id=?""",
            (state, started_at, finished_at, artifact_name, artifact_hash,
             artifact_size, error_message, now_ts(), build_id),
        )
        updated = conn.execute("SELECT * FROM android_builds WHERE id=?", (build_id,)).fetchone()
    return updated


@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    ready = executor.is_configured()
    return {
        "service": "android-build",
        "status": "ok" if ready else "degraded",
        "version": SERVICE_VERSION,
        "executor": "kubernetes" if ready else "not_configured",
        "message": "" if ready else executor.readiness_error,
        "worker_image": os.getenv("ANDROID_BUILD_WORKER_IMAGE", "ghcr.io/itmahdik/appam-android-builder:feat-appam-platform-foundation"),
    }


@app.get("/health/live")
def liveness():
    # Storage and Kubernetes readiness must not trigger a controller restart loop.
    with db() as conn:
        conn.execute("SELECT 1")
    return {"service": "android-build", "status": "alive", "version": SERVICE_VERSION}


def refresh_active_builds(owner_id: str) -> None:
    """Refresh terminal worker states before enforcing per-user active-build quotas."""
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM android_builds WHERE owner_id=? AND state IN ('queued','running')",
            (owner_id,),
        ).fetchall()
    for row in rows:
        sync_build_status(row)


@app.post("/v1/builds", status_code=202)
async def create_build(
    payload: BuildRequest,
    authorization: str | None = Header(default=None),
    user: dict = Depends(current_user),
):
    if not authorization:
        raise HTTPException(status_code=401, detail="Authentication required.")
    refresh_active_builds(user["id"])
    with db() as conn:
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM android_builds WHERE owner_id=? AND state IN ('queued','running')",
            (user["id"],),
        ).fetchone()["n"]
        day_start = now_ts() - 24 * 60 * 60
        recent = conn.execute(
            "SELECT COUNT(*) AS n FROM android_builds WHERE owner_id=? AND created_at>=?",
            (user["id"], day_start),
        ).fetchone()["n"]
    if active >= MAX_ACTIVE_BUILDS_PER_USER:
        raise HTTPException(status_code=429, detail="You already have the maximum number of active builds.")
    if recent >= MAX_BUILDS_PER_DAY_PER_USER:
        raise HTTPException(status_code=429, detail="Daily build limit reached.")

    version = await fetch_project_version(payload.project_id, payload.project_version_id, authorization)
    build_id = str(uuid.uuid4())
    timestamp = now_ts()
    # Serialize the final quota check and reservation so concurrent requests cannot
    # exceed per-user concurrency or daily-build limits.
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM android_builds WHERE owner_id=? AND state IN ('queued','running')",
            (user["id"],),
        ).fetchone()["n"]
        recent = conn.execute(
            "SELECT COUNT(*) AS n FROM android_builds WHERE owner_id=? AND created_at>=?",
            (user["id"], timestamp - 24 * 60 * 60),
        ).fetchone()["n"]
        if active >= MAX_ACTIVE_BUILDS_PER_USER:
            raise HTTPException(status_code=429, detail="You already have the maximum number of active builds.")
        if recent >= MAX_BUILDS_PER_DAY_PER_USER:
            raise HTTPException(status_code=429, detail="Daily build limit reached.")
        conn.execute(
            """INSERT INTO android_builds(id,owner_id,project_id,project_version_id,variant,state,
               created_at,updated_at) VALUES(?,?,?,?,?,'queued',?,?)""",
            (build_id, user["id"], payload.project_id, payload.project_version_id,
             payload.variant, timestamp, timestamp),
        )
    try:
        materialize_snapshot(build_id, version.get("files"))
    except Exception:
        import shutil
        shutil.rmtree(DATA_ROOT / build_id, ignore_errors=True)
        with db() as conn:
            conn.execute("DELETE FROM android_builds WHERE id=?", (build_id,))
        raise
    try:
        job_name = executor.submit(build_id, payload.variant)
    except (BuildExecutorError, ExecutorNotConfigured) as exc:
        with db() as conn:
            conn.execute(
                "UPDATE android_builds SET state='failed',error_message=?,finished_at=?,updated_at=? WHERE id=?",
                (str(exc)[:500], now_ts(), now_ts(), build_id),
            )
        import shutil
        shutil.rmtree(DATA_ROOT / build_id, ignore_errors=True)
        raise HTTPException(status_code=503, detail="Android build workers are unavailable.") from exc
    except Exception as exc:
        with db() as conn:
            conn.execute(
                "UPDATE android_builds SET state='failed',error_message=?,finished_at=?,updated_at=? WHERE id=?",
                ("Unable to schedule Android build.", now_ts(), now_ts(), build_id),
            )
        import shutil
        shutil.rmtree(DATA_ROOT / build_id, ignore_errors=True)
        raise HTTPException(status_code=503, detail="Unable to schedule Android build.") from exc
    with db() as conn:
        conn.execute("UPDATE android_builds SET job_name=?,updated_at=? WHERE id=?",
                     (job_name, now_ts(), build_id))
        row = conn.execute("SELECT * FROM android_builds WHERE id=?", (build_id,)).fetchone()
    return build_view(row)


@app.get("/v1/builds")
def list_builds(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(current_user),
):
    with db() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM android_builds WHERE owner_id=?",
                             (user["id"],)).fetchone()["n"]
        rows = conn.execute(
            "SELECT * FROM android_builds WHERE owner_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (user["id"], limit, offset),
        ).fetchall()
    return {"items": [build_view(row) for row in rows], "total": total, "limit": limit, "offset": offset}


@app.get("/v1/builds/{build_id}")
def get_build(build_id: str, user: dict = Depends(current_user)):
    row = owned_build(build_id, user["id"])
    row = sync_build_status(row)
    return {"build": build_view(row)}


@app.get("/v1/builds/{build_id}/logs")
def get_build_logs(build_id: str, user: dict = Depends(current_user)):
    row = owned_build(build_id, user["id"])
    if not row["job_name"]:
        return {"build_id": build_id, "logs": ""}
    try:
        logs = executor.logs(row["job_name"])
    except (BuildExecutorError, ExecutorNotConfigured):
        logs = "Build logs are unavailable."
    return {"build_id": build_id, "logs": logs[-60000:]}


@app.get("/v1/builds/{build_id}/artifact")
def download_artifact(build_id: str, user: dict = Depends(current_user)):
    row = owned_build(build_id, user["id"])
    row = sync_build_status(row)
    if row["state"] != "succeeded":
        raise HTTPException(status_code=409, detail="APK is not ready.")
    path = (DATA_ROOT / build_id / "output" / "app-debug.apk").resolve()
    if not path.is_relative_to((DATA_ROOT / build_id).resolve()) or not path.is_file():
        raise HTTPException(status_code=404, detail="APK artifact not found.")
    digest = hashlib.sha256()
    with path.open("rb") as artifact:
        for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
            digest.update(chunk)
    digest = digest.hexdigest()
    if digest != row["artifact_sha256"]:
        raise HTTPException(status_code=409, detail="APK integrity check failed.")
    return FileResponse(path, media_type="application/vnd.android.package-archive",
                        filename="app-debug.apk")


@app.delete("/v1/builds/{build_id}")
def cancel_build(build_id: str, user: dict = Depends(current_user)):
    row = owned_build(build_id, user["id"])
    row = sync_build_status(row)
    if row["state"] in ("succeeded", "failed", "timed_out", "cancelled"):
        raise HTTPException(status_code=409, detail="Build is already finished.")
    if row["job_name"]:
        try:
            executor.cancel(row["job_name"])
        except (BuildExecutorError, ExecutorNotConfigured) as exc:
            raise HTTPException(status_code=503, detail="Could not cancel the build worker.") from exc
    with db() as conn:
        conn.execute("UPDATE android_builds SET state='cancelled',finished_at=?,updated_at=? WHERE id=?",
                     (now_ts(), now_ts(), build_id))
    return {"build_id": build_id, "status": "cancelled"}
