"""Appam Android Runtime Service.

Owns Android Emulator sessions independently from the Android Build Service.
Each session gets a separate AVD, emulator process, ADB serial and APK install.
The service requires a Linux KVM device and never silently falls back to TCG.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import jwt
import httpx
from pydantic import BaseModel, Field, field_validator
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from PIL import Image

SERVICE_VERSION = "1.0.0"
PORT = int(os.getenv("PORT", "8008"))
BUILD_URL = os.getenv("BUILD_URL", "http://android-build:8005").rstrip("/")
DATA_ROOT = Path(os.getenv("ANDROID_RUNTIME_DATA_DIR", "/data"))
DATABASE_PATH = os.getenv("ANDROID_RUNTIME_DATABASE_PATH", str(DATA_ROOT / "runtime.sqlite3"))
JWT_SECRET = os.getenv("IDENTITY_JWT_SECRET", "")
APP_ENV = os.getenv("APP_ENV", "development").lower()
ANDROID_HOME = Path(os.getenv("ANDROID_HOME", "/opt/android-sdk"))
AVD_HOME = Path(os.getenv("ANDROID_AVD_HOME", str(DATA_ROOT / "avd")))
SESSION_ROOT = DATA_ROOT / "sessions"
EMULATOR_BIN = ANDROID_HOME / "emulator" / "emulator"
ADB_BIN = ANDROID_HOME / "platform-tools" / "adb"
AVDMANAGER_BIN = ANDROID_HOME / "cmdline-tools" / "latest" / "bin" / "avdmanager"
AAPT_BIN = ANDROID_HOME / "build-tools" / "36.0.0" / "aapt"
MAX_APK_BYTES = int(os.getenv("ANDROID_RUNTIME_MAX_APK_BYTES", str(100 * 1024 * 1024)))
MAX_ACTIVE_SESSIONS = int(os.getenv("ANDROID_RUNTIME_MAX_ACTIVE_SESSIONS", "3"))
MAX_SESSIONS_PER_USER = int(os.getenv("ANDROID_RUNTIME_MAX_PER_USER", "1"))
BOOT_TIMEOUT_SECONDS = int(os.getenv("ANDROID_RUNTIME_BOOT_TIMEOUT_SECONDS", "180"))
FRAME_INTERVAL_SECONDS = float(os.getenv("ANDROID_RUNTIME_FRAME_INTERVAL_SECONDS", "0.20"))
SESSION_DISCONNECT_GRACE_SECONDS = int(os.getenv("ANDROID_RUNTIME_DISCONNECT_GRACE_SECONDS", "300"))
SCREEN_MAX_WIDTH = int(os.getenv("ANDROID_RUNTIME_SCREEN_MAX_WIDTH", "540"))
SESSION_PORT_START = int(os.getenv("ANDROID_RUNTIME_PORT_START", "5554"))
SESSION_PORT_END = int(os.getenv("ANDROID_RUNTIME_PORT_END", "5594"))
SYSTEM_IMAGE = os.getenv("ANDROID_RUNTIME_SYSTEM_IMAGE", "system-images;android-36;google_apis;x86_64")

if APP_ENV == "production" and len(JWT_SECRET) < 32:
    raise RuntimeError("IDENTITY_JWT_SECRET must contain at least 32 characters in production.")
if not JWT_SECRET:
    JWT_SECRET = "local-development-only-change-this-secret-before-deploying"

processes: dict[str, dict[str, Any]] = {}
session_lock = asyncio.Lock()


@contextmanager
def db():
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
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
        CREATE TABLE IF NOT EXISTS runtime_sessions (
          id TEXT PRIMARY KEY,
          owner_id TEXT NOT NULL,
          project_id TEXT NOT NULL,
          build_id TEXT NOT NULL,
          state TEXT NOT NULL,
          avd_name TEXT NOT NULL,
          emulator_port INTEGER NOT NULL,
          package_name TEXT,
          activity_name TEXT,
          apk_sha256 TEXT NOT NULL,
          apk_size INTEGER NOT NULL,
          error_message TEXT,
          created_at INTEGER NOT NULL,
          started_at INTEGER,
          stopped_at INTEGER,
          updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_runtime_owner_created
          ON runtime_sessions(owner_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_runtime_state_port
          ON runtime_sessions(state, emulator_port);
        """)
        # Emulator processes are not assumed to survive a control-plane restart.
        conn.execute(
            "UPDATE runtime_sessions SET state='interrupted',error_message='Runtime service restarted.',updated_at=? "
            "WHERE state IN ('starting','running')",
            (int(time.time()),),
        )


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    try:
        claims = jwt.decode(
            authorization[7:].strip(), JWT_SECRET, algorithms=["HS256"], issuer="appam-identity"
        )
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Invalid access claims")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Access token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid access token.")
    return {"id": claims["sub"]}


def decode_access_token(value: str) -> dict:
    try:
        claims = jwt.decode(value, JWT_SECRET, algorithms=["HS256"], issuer="appam-identity")
        if claims.get("type") != "access" or not isinstance(claims.get("sub"), str):
            raise jwt.InvalidTokenError("Invalid access claims")
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=4401, detail="Invalid or expired runtime stream token.") from exc
    return {"id": claims["sub"]}


ALLOW_SOFTWARE_ACCELERATION = os.getenv("ANDROID_RUNTIME_ALLOW_SOFTWARE_ACCELERATION", "false").lower() in ("1", "true", "yes")
ACCELERATOR_MODE = os.getenv("ANDROID_RUNTIME_ACCELERATOR", "auto").strip().lower()
EMULATOR_MEMORY_MB = int(os.getenv("ANDROID_RUNTIME_EMULATOR_MEMORY_MB", "1536"))
EMULATOR_CORES = int(os.getenv("ANDROID_RUNTIME_EMULATOR_CORES", "2"))

def android_sdk_preflight() -> tuple[bool, str]:
    required = (
        (EMULATOR_BIN, "Android Emulator binary"),
        (ADB_BIN, "Android Debug Bridge"),
        (AVDMANAGER_BIN, "Android Virtual Device Manager"),
        (AAPT_BIN, "Android package inspection tool (aapt)"),
        (ANDROID_HOME / "system-images" / "android-36" / "google_apis" / "x86_64", "Android 36 x86_64 Google APIs system image"),
    )
    for path, label in required:
        if not path.exists():
            return False, f"{label} is missing: {path}"
    return True, "Android SDK and Android 36 emulator image are available."


def emulator_environment(acceleration: str) -> dict[str, str]:
    if acceleration not in ("kvm", "software"):
        raise ValueError("Unsupported Android Emulator acceleration mode.")
    env = {**os.environ, "ANDROID_AVD_HOME": str(AVD_HOME)}
    if acceleration == "software":
        # Android Emulator 37.3+ requires an explicit opt-in for slow TCG mode.
        env["ANDROID_I_WANT_MY_TCG"] = "yes"
    else:
        env.pop("ANDROID_I_WANT_MY_TCG", None)
    return env


def detect_kvm() -> tuple[bool, str]:
    sdk_ready, sdk_detail = android_sdk_preflight()
    if not sdk_ready:
        return False, sdk_detail
    kvm_path = Path("/dev/kvm")
    if not kvm_path.exists():
        return False, "KVM device /dev/kvm is not mounted into the Runtime Service."
    if not os.access(kvm_path, os.R_OK | os.W_OK):
        return False, "Runtime Service cannot read and write /dev/kvm."
    try:
        result = __import__("subprocess").run([str(EMULATOR_BIN), "-accel-check"], capture_output=True, text=True, timeout=15, check=False)
    except Exception as exc:
        return False, f"Android Emulator acceleration check failed: {exc}"
    if result.returncode != 0:
        return False, (result.stderr or result.stdout or "KVM acceleration is unavailable.").strip()[-500:]
    return True, (result.stdout or "KVM acceleration is available.").strip()[-500:]


def resolve_acceleration() -> tuple[str | None, str]:
    if ACCELERATOR_MODE not in ("auto", "kvm", "software"):
        return None, "ANDROID_RUNTIME_ACCELERATOR must be auto, kvm, or software."
    kvm_ready, kvm_detail = detect_kvm()
    if ACCELERATOR_MODE in ("auto", "kvm") and kvm_ready:
        return "kvm", kvm_detail
    if ACCELERATOR_MODE == "kvm":
        return None, kvm_detail
    if APP_ENV == "production":
        return None, "Production Android Runtime requires hardware KVM acceleration."
    if not ALLOW_SOFTWARE_ACCELERATION:
        return None, kvm_detail + " Enable software acceleration explicitly for local development."
    sdk_ready, sdk_detail = android_sdk_preflight()
    if not sdk_ready:
        return None, sdk_detail
    return "software", "Android Emulator is available with software acceleration. This mode is for development only."


def runtime_capabilities() -> dict:
    mode, detail = resolve_acceleration()
    ready = mode in ("kvm", "software")
    kvm = mode == "kvm"
    return {
        "service": "android-runtime",
        "status": "ready" if ready else "unavailable",
        "kvm": kvm,
        "hardware_acceleration": kvm,
        "acceleration_mode": mode,
        "android_emulator": ready,
        "apk_execution": ready,
        "screen_stream": ready,
        "touch_input": ready,
        "adb": ADB_BIN.is_file(),
        "max_active_sessions": MAX_ACTIVE_SESSIONS,
        "boot_timeout_seconds": BOOT_TIMEOUT_SECONDS,
        "message": detail,
    }

class RuntimeSessionRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=80)
    build_id: str = Field(min_length=1, max_length=80)

    @field_validator("project_id", "build_id")
    @classmethod
    def safe_identifiers(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
            raise ValueError("Project and build identifiers contain unsupported characters.")
        return value


async def fetch_verified_build_artifact(
    project_id: str, build_id: str, authorization: str, target: Path,
) -> tuple[str, str, str, int]:
    headers = {"Authorization": authorization}
    try:
        async with httpx.AsyncClient(base_url=BUILD_URL, timeout=httpx.Timeout(60.0, connect=10.0)) as client:
            metadata_response = await client.get(f"/v1/builds/{build_id}", headers=headers)
            if metadata_response.status_code == 404:
                raise HTTPException(status_code=404, detail="Build not found for this account.")
            if metadata_response.status_code in (401, 403):
                raise HTTPException(status_code=401, detail="Build Service rejected the current Identity session.")
            if metadata_response.status_code >= 500:
                raise HTTPException(status_code=503, detail="Build Service is temporarily unavailable.")
            if metadata_response.status_code != 200:
                raise HTTPException(status_code=502, detail="Build Service returned an unexpected response.")
            try:
                build = metadata_response.json()["build"]
                artifact = build["artifact"]
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(status_code=502, detail="Build Service returned incomplete artifact metadata.") from exc
            if build.get("id") != build_id or build.get("project_id") != project_id:
                raise HTTPException(status_code=404, detail="Build does not belong to the requested project.")
            if build.get("status") != "succeeded" or not isinstance(artifact, dict):
                raise HTTPException(status_code=409, detail="Only a successful Android Build can be run.")
            expected_sha = artifact.get("sha256")
            expected_size = artifact.get("size_bytes")
            if (
                not isinstance(expected_sha, str)
                or not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha)
                or isinstance(expected_size, bool)
                or not isinstance(expected_size, int)
                or expected_size <= 0
                or expected_size > MAX_APK_BYTES
            ):
                raise HTTPException(status_code=502, detail="Build Service artifact metadata failed validation.")

            digest = hashlib.sha256()
            total = 0
            async with client.stream(
                "GET", f"/v1/builds/{build_id}/artifact", headers=headers
            ) as artifact_response:
                if artifact_response.status_code == 404:
                    raise HTTPException(status_code=404, detail="Build artifact not found.")
                if artifact_response.status_code in (401, 403):
                    raise HTTPException(status_code=401, detail="Build Service rejected artifact access.")
                if artifact_response.status_code >= 500:
                    raise HTTPException(status_code=503, detail="Build artifact service is temporarily unavailable.")
                if artifact_response.status_code != 200:
                    raise HTTPException(status_code=502, detail="Build artifact could not be retrieved.")
                advertised = artifact_response.headers.get("content-length")
                if advertised and advertised.isdigit() and int(advertised) != expected_size:
                    raise HTTPException(status_code=502, detail="Build artifact size did not match its metadata.")
                with target.open("xb") as output:
                    async for chunk in artifact_response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_APK_BYTES or total > expected_size:
                            raise HTTPException(status_code=413, detail="Build artifact exceeds its declared size.")
                        digest.update(chunk)
                        output.write(chunk)
            actual_sha = digest.hexdigest()
            if total != expected_size or actual_sha.lower() != expected_sha.lower():
                raise HTTPException(status_code=409, detail="Build artifact integrity check failed.")
            return expected_sha.lower(), actual_sha.lower(), str(build.get("project_version_id", "")), total
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    except httpx.HTTPError as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=503, detail="Build Service could not be reached.") from exc

def owned_session(session_id: str, owner_id: str) -> sqlite3.Row:
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM runtime_sessions WHERE id=? AND owner_id=?", (session_id, owner_id)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Runtime session not found.")
    return row


def session_view(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "build_id": row["build_id"],
        "status": row["state"],
        "package_name": row["package_name"],
        "activity_name": row["activity_name"],
        "apk_sha256": row["apk_sha256"],
        "apk_size_bytes": row["apk_size"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "stopped_at": row["stopped_at"],
        "error": row["error_message"],
        "stream_path": f"/v1/runtime/sessions/{row['id']}/stream",
    }


def run_command(*args: str, timeout: int = 30, input_text: str | None = None) -> tuple[int, str, str]:
    import subprocess
    result = subprocess.run(
        list(args), input=input_text, capture_output=True, text=True, timeout=timeout, check=False
    )
    return result.returncode, result.stdout, result.stderr


async def async_command(*args: str, timeout: int = 30, binary: bool = False) -> tuple[int, Any, Any]:
    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        raise
    if binary:
        return process.returncode or 0, stdout, stderr
    return process.returncode or 0, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


async def create_avd(avd_name: str) -> None:
    AVD_HOME.mkdir(parents=True, exist_ok=True)
    rc, out, err = await asyncio.to_thread(
        run_command, str(AVDMANAGER_BIN), "create", "avd",
        "--name", avd_name, "--package", SYSTEM_IMAGE, "--device", "pixel_2", "--force",
        timeout=120, input_text="no\n",
    )
    if rc != 0:
        raise RuntimeError(f"Could not create Android Virtual Device: {(err or out)[-700:]}")


async def wait_for_boot(serial: str, process: asyncio.subprocess.Process) -> None:
    deadline = time.monotonic() + BOOT_TIMEOUT_SECONDS
    await async_command(str(ADB_BIN), "-s", serial, "wait-for-device", timeout=BOOT_TIMEOUT_SECONDS)
    while time.monotonic() < deadline:
        if process.returncode is not None:
            raise RuntimeError(f"Android Emulator exited during boot (exit={process.returncode}).")
        rc, out, _ = await async_command(
            str(ADB_BIN), "-s", serial, "shell", "getprop", "sys.boot_completed", timeout=10
        )
        if rc == 0 and out.strip() == "1":
            await async_command(str(ADB_BIN), "-s", serial, "shell", "input", "keyevent", "82", timeout=10)
            return
        await asyncio.sleep(2)
    raise TimeoutError("Android Emulator did not finish booting before the configured timeout.")


async def inspect_apk(path: Path) -> tuple[str, str]:
    if not zipfile.is_zipfile(path):
        raise ValueError("Uploaded artifact is not a valid APK archive.")
    rc, out, err = await async_command(str(AAPT_BIN), "dump", "badging", str(path), timeout=30)
    if rc != 0:
        raise ValueError(f"Android package metadata could not be read: {(err or out)[-500:]}")
    package_match = re.search(r"^package: name='([A-Za-z0-9_.]+)'", out, re.MULTILINE)
    activity_match = re.search(r"^launchable-activity: name='([^']+)'", out, re.MULTILINE)
    if not package_match or not activity_match:
        raise ValueError("APK must contain a launchable Android Activity.")
    return package_match.group(1), activity_match.group(1)


async def stop_process(session_id: str) -> None:
    runtime = processes.pop(session_id, None)
    if runtime:
        process = runtime["process"]
        if process.returncode is None:
            import signal
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
        runtime.get("log_handle") and runtime["log_handle"].close()
    with db() as conn:
        row = conn.execute("SELECT avd_name FROM runtime_sessions WHERE id=?", (session_id,)).fetchone()
    if row:
        await async_command(str(AVDMANAGER_BIN), "delete", "avd", "--name", row["avd_name"], timeout=30)
    shutil.rmtree(SESSION_ROOT / session_id, ignore_errors=True)


async def start_session(session_id: str) -> sqlite3.Row:
    with db() as conn:
        row = conn.execute("SELECT * FROM runtime_sessions WHERE id=?", (session_id,)).fetchone()
    if not row:
        raise RuntimeError("Runtime session reservation disappeared.")
    avd_name = row["avd_name"]
    serial = f"emulator-{row['emulator_port']}"
    session_dir = SESSION_ROOT / session_id
    avd_data = session_dir / "avd-data"
    avd_data.mkdir(parents=True, exist_ok=True)
    await create_avd(avd_name)

    log_handle = (session_dir / "emulator.log").open("ab")
    acceleration, acceleration_detail = resolve_acceleration()
    if acceleration not in ("kvm", "software"):
        raise RuntimeError(f"Android Emulator acceleration is unavailable: {acceleration_detail}")
    command = [
        str(EMULATOR_BIN), "-avd", avd_name, "-port", str(row["emulator_port"]),
        "-datadir", str(avd_data), "-no-window", "-no-audio", "-no-boot-anim",
        "-gpu", "swiftshader_indirect", "-accel", "on" if acceleration == "kvm" else "off",
        "-memory", str(EMULATOR_MEMORY_MB), "-cores", str(EMULATOR_CORES),
        "-no-snapshot", "-wipe-data", "-no-metrics",
    ]
    process = await asyncio.create_subprocess_exec(
        *command, stdout=log_handle, stderr=asyncio.subprocess.STDOUT,
        env=emulator_environment(acceleration), start_new_session=True,
    )
    processes[session_id] = {"process": process, "serial": serial, "log_handle": log_handle, "stream_clients": 0, "last_activity": time.monotonic()}
    try:
        await wait_for_boot(serial, process)
        apk_path = session_dir / "app.apk"
        rc, out, err = await async_command(
            str(ADB_BIN), "-s", serial, "install", "-r", "-t", str(apk_path), timeout=180
        )
        if rc != 0:
            raise RuntimeError(f"APK installation failed: {(err or out)[-600:]}")
        rc, out, err = await async_command(
            str(ADB_BIN), "-s", serial, "shell", "am", "start", "-W",
            "-n", f"{row['package_name']}/{row['activity_name']}", timeout=60,
        )
        if rc != 0 or "Error" in out:
            raise RuntimeError(f"APK launch failed: {(err or out)[-600:]}")
        with db() as conn:
            conn.execute(
                "UPDATE runtime_sessions SET state='running',started_at=?,updated_at=? WHERE id=?",
                (int(time.time()), int(time.time()), session_id),
            )
            return conn.execute("SELECT * FROM runtime_sessions WHERE id=?", (session_id,)).fetchone()
    except Exception:
        await stop_process(session_id)
        raise


def allocate_port(conn: sqlite3.Connection) -> int:
    occupied = {
        int(row[0]) for row in conn.execute(
            "SELECT emulator_port FROM runtime_sessions WHERE state IN ('starting','running')"
        ).fetchall()
    }
    for port in range(SESSION_PORT_START, SESSION_PORT_END + 1, 2):
        if port not in occupied:
            return port
    raise HTTPException(status_code=503, detail="No Android Emulator slots are currently available.")


async def boot_runtime_session(session_id: str) -> None:
    try:
        async with session_lock:
            row = await start_session(session_id)
        # row is intentionally not returned to the request handler; state is in SQLite.
    except Exception as exc:
        with db() as conn:
            conn.execute(
                "UPDATE runtime_sessions SET state='failed',error_message=?,stopped_at=?,updated_at=? WHERE id=?",
                (str(exc)[:700], int(time.time()), int(time.time()), session_id),
            )
        await stop_process(session_id)


async def reap_disconnected_sessions() -> None:
    while True:
        await asyncio.sleep(15)
        now = time.monotonic()
        candidates = [
            session_id for session_id, runtime in list(processes.items())
            if runtime.get("stream_clients", 0) == 0
            and now - runtime.get("last_activity", now) >= SESSION_DISCONNECT_GRACE_SECONDS
        ]
        for session_id in candidates:
            async with session_lock:
                runtime = processes.get(session_id)
                if not runtime or runtime.get("stream_clients", 0) != 0:
                    continue
                if time.monotonic() - runtime.get("last_activity", time.monotonic()) < SESSION_DISCONNECT_GRACE_SECONDS:
                    continue
                await stop_process(session_id)
                timestamp = int(time.time())
                with db() as conn:
                    conn.execute(
                        "UPDATE runtime_sessions SET state='expired',error_message='Emulator session disconnected and expired.',stopped_at=?,updated_at=? WHERE id=? AND state='running'",
                        (timestamp, timestamp, session_id),
                    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    AVD_HOME.mkdir(parents=True, exist_ok=True)
    SESSION_ROOT.mkdir(parents=True, exist_ok=True)
    init_db()
    janitor = asyncio.create_task(reap_disconnected_sessions())
    yield
    janitor.cancel()
    await asyncio.gather(janitor, return_exceptions=True)
    for session_id in list(processes):
        await stop_process(session_id)


app = FastAPI(title="Appam Android Runtime Service", version=SERVICE_VERSION, lifespan=lifespan)


@app.get("/health/live")
async def liveness():
    return {"service": "android-runtime", "status": "alive", "version": SERVICE_VERSION}


@app.get("/health")
async def health():
    capabilities = runtime_capabilities()
    return JSONResponse(
        {"service": "android-runtime", "version": SERVICE_VERSION, **capabilities},
        status_code=200 if capabilities["status"] == "ready" else 503,
    )


@app.get("/v1/runtime/capabilities")
async def get_runtime_capabilities():
    return runtime_capabilities()


@app.post("/v1/runtime/sessions", status_code=202)
async def create_runtime_session(
    payload: RuntimeSessionRequest,
    authorization: str | None = Header(default=None),
    user: dict = Depends(current_user),
):
    capabilities = runtime_capabilities()
    if capabilities["status"] != "ready":
        raise HTTPException(status_code=503, detail=capabilities["message"])
    if not authorization:
        raise HTTPException(status_code=401, detail="Authentication required.")

    session_id = str(uuid.uuid4())
    session_dir = SESSION_ROOT / session_id
    session_dir.mkdir(parents=True, exist_ok=False)
    apk_path = session_dir / "app.apk"
    try:
        expected_sha, actual_sha, project_version_id, total = await fetch_verified_build_artifact(
            payload.project_id, payload.build_id, authorization, apk_path
        )
        package_name, activity_name = await inspect_apk(apk_path)
    except HTTPException:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail=f"Verified Build APK could not be prepared: {str(exc)[:500]}") from exc

    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        active_total = conn.execute(
            "SELECT COUNT(*) FROM runtime_sessions WHERE state IN ('starting','running')"
        ).fetchone()[0]
        active_user = conn.execute(
            "SELECT COUNT(*) FROM runtime_sessions WHERE owner_id=? AND state IN ('starting','running')",
            (user["id"],),
        ).fetchone()[0]
        if active_total >= MAX_ACTIVE_SESSIONS or active_user >= MAX_SESSIONS_PER_USER:
            shutil.rmtree(session_dir, ignore_errors=True)
            raise HTTPException(status_code=429, detail="Runtime session limit reached.")
        port = allocate_port(conn)
        now = int(time.time())
        avd_name = "appam_" + session_id.replace("-", "")[:20]
        conn.execute(
            """INSERT INTO runtime_sessions
               (id,owner_id,project_id,build_id,state,avd_name,emulator_port,package_name,
                activity_name,apk_sha256,apk_size,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (session_id, user["id"], payload.project_id, payload.build_id, "starting", avd_name, port,
             package_name, activity_name, actual_sha, total, now, now),
        )

    asyncio.create_task(boot_runtime_session(session_id))
    return {"session": {
        "id": session_id, "project_id": payload.project_id, "build_id": payload.build_id,
        "project_version_id": project_version_id, "status": "starting",
        "package_name": package_name, "activity_name": activity_name,
        "apk_sha256": expected_sha, "apk_size_bytes": total,
        "stream_path": f"/v1/runtime/sessions/{session_id}/stream",
    }}


@app.get("/v1/runtime/sessions")
async def list_runtime_sessions(user: dict = Depends(current_user)):
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM runtime_sessions WHERE owner_id=? ORDER BY created_at DESC LIMIT 50",
            (user["id"],),
        ).fetchall()
    return {"items": [session_view(row) for row in rows]}


@app.get("/v1/runtime/sessions/{session_id}")
async def get_runtime_session(session_id: str, user: dict = Depends(current_user)):
    row = owned_session(session_id, user["id"])
    process = processes.get(session_id, {}).get("process")
    if row["state"] == "running" and process and process.returncode is not None:
        with db() as conn:
            conn.execute(
                "UPDATE runtime_sessions SET state='failed',error_message='Android Emulator process exited.',stopped_at=?,updated_at=? WHERE id=?",
                (int(time.time()), int(time.time()), session_id),
            )
        row = owned_session(session_id, user["id"])
    return {"session": session_view(row)}


@app.delete("/v1/runtime/sessions/{session_id}")
async def delete_runtime_session(session_id: str, user: dict = Depends(current_user)):
    row = owned_session(session_id, user["id"])
    async with session_lock:
        await stop_process(session_id)
    now = int(time.time())
    with db() as conn:
        conn.execute(
            "UPDATE runtime_sessions SET state='stopped',stopped_at=?,updated_at=? WHERE id=?",
            (now, now, session_id),
        )
        row = conn.execute("SELECT * FROM runtime_sessions WHERE id=?", (session_id,)).fetchone()
    return {"session": session_view(row)}


async def capture_jpeg(serial: str) -> bytes:
    rc, png, err = await async_command(
        str(ADB_BIN), "-s", serial, "exec-out", "screencap", "-p", timeout=15, binary=True
    )
    if rc != 0 or not png:
        raise RuntimeError(f"Android screenshot capture failed: {str(err)[-300:]}")
    from io import BytesIO
    with Image.open(BytesIO(png)) as image:
        image = image.convert("RGB")
        if image.width > SCREEN_MAX_WIDTH:
            height = max(1, round(image.height * SCREEN_MAX_WIDTH / image.width))
            image = image.resize((SCREEN_MAX_WIDTH, height), Image.Resampling.LANCZOS)
        output = BytesIO()
        image.save(output, format="JPEG", quality=72, optimize=True)
        return output.getvalue()


def normalized_coordinate(value: object, dimension: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ValueError("Touch coordinates must be normalized numbers between 0 and 1.")
    return max(0, min(dimension - 1, round(float(value) * (dimension - 1))))


async def touch_input(serial: str, message: dict) -> dict:
    action = message.get("type")
    rc, out, err = await async_command(str(ADB_BIN), "-s", serial, "shell", "wm", "size", timeout=10)
    match = re.search(r"(\d+)x(\d+)", out)
    width, height = (int(match.group(1)), int(match.group(2))) if match else (1080, 1920)
    if action == "tap":
        x = normalized_coordinate(message.get("x"), width)
        y = normalized_coordinate(message.get("y"), height)
        args = ["tap", str(x), str(y)]
    elif action == "swipe":
        x1 = normalized_coordinate(message.get("x1"), width)
        y1 = normalized_coordinate(message.get("y1"), height)
        x2 = normalized_coordinate(message.get("x2"), width)
        y2 = normalized_coordinate(message.get("y2"), height)
        duration = message.get("duration_ms", 300)
        if isinstance(duration, bool) or not isinstance(duration, int) or not 50 <= duration <= 2000:
            raise ValueError("Swipe duration must be an integer between 50 and 2000 ms.")
        args = ["swipe", str(x1), str(y1), str(x2), str(y2), str(duration)]
    else:
        raise ValueError("Only tap and swipe input are supported.")
    rc, out, err = await async_command(str(ADB_BIN), "-s", serial, "shell", "input", *args, timeout=10)
    if rc != 0:
        raise RuntimeError((err or out)[-300:])
    return {"type": "input_ack", "action": action}


@app.websocket("/v1/runtime/sessions/{session_id}/stream")
async def runtime_stream(websocket: WebSocket, session_id: str):
    await websocket.accept()
    try:
        auth_message = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        token = auth_message.get("token", "") if isinstance(auth_message, dict) else ""
        if (
            not isinstance(auth_message, dict)
            or auth_message.get("type") != "auth"
            or not isinstance(token, str)
            or not token
            or len(token) > 8192
        ):
            raise HTTPException(status_code=4401, detail="Runtime stream authentication message is invalid.")
        user = decode_access_token(token)
        row = owned_session(session_id, user["id"])
    except asyncio.TimeoutError:
        await websocket.close(code=4408)
        return
    except WebSocketDisconnect:
        return
    except (ValueError, TypeError):
        await websocket.close(code=4401)
        return
    except HTTPException as exc:
        await websocket.close(code=4401 if exc.status_code == 4401 else 4404)
        return

    runtime = processes.get(session_id)
    if row["state"] != "running" or not runtime or runtime["process"].returncode is not None:
        await websocket.close(code=4409)
        return
    runtime["last_activity"] = time.monotonic()
    serial = runtime["serial"]
    await websocket.send_json({"type": "auth_ack", "session_id": session_id})
    runtime["stream_clients"] = runtime.get("stream_clients", 0) + 1

    async def stream_frames():
        while True:
            frame = await capture_jpeg(serial)
            await websocket.send_bytes(frame)
            runtime["last_activity"] = time.monotonic()
            await asyncio.sleep(FRAME_INTERVAL_SECONDS)

    async def receive_input():
        while True:
            try:
                message = await websocket.receive_json()
            except ValueError:
                await websocket.send_json({"type": "input_error", "message": "Input must be valid JSON."})
                continue
            try:
                result = await touch_input(serial, message)
                await websocket.send_json(result)
            except (ValueError, RuntimeError) as exc:
                await websocket.send_json({"type": "input_error", "message": str(exc)[:300]})

    tasks = [asyncio.create_task(stream_frames()), asyncio.create_task(receive_input())]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in pending:
            task.cancel()
        for task in done:
            error = task.exception()
            if error and not isinstance(error, WebSocketDisconnect):
                raise error
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        runtime["stream_clients"] = max(0, runtime.get("stream_clients", 1) - 1)
        runtime["last_activity"] = time.monotonic()
