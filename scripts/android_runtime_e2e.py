#!/usr/bin/env python3
"""Real APK -> dedicated Runtime Service -> booted AVD -> stream -> touch E2E."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

import httpx
import jwt
import websockets


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8008")
    parser.add_argument("--screenshot", required=True)
    args = parser.parse_args()

    secret = os.environ["IDENTITY_JWT_SECRET"]
    token = jwt.encode(
        {"sub": "ci-runtime-owner", "iss": "appam-identity", "iat": int(time.time()),
         "exp": int(time.time()) + 3600, "type": "access", "roles": ["user"]},
        secret, algorithm="HS256",
    )
    headers = {
        "Authorization": f"Bearer {token}",
    }
    timeout = httpx.Timeout(120.0, connect=15.0)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=timeout) as client:
        capabilities = (await client.get("/v1/runtime/capabilities")).json()
        required = ("kvm", "android_emulator", "apk_execution", "screen_stream", "touch_input")
        missing = [key for key in required if capabilities.get(key) is not True]
        if missing:
            raise RuntimeError(f"Runtime capabilities are not active: {missing}; {capabilities}")
        response = await client.post(
            "/v1/runtime/sessions", headers=headers,
            json={"project_id": args.project_id, "build_id": args.build_id},
        )
        response.raise_for_status()
        session = response.json()["session"]
        session_id = session["id"]
        print(f"RUNTIME_SESSION_CREATED id={session_id} package={session['package_name']}")
        try:
            deadline = time.monotonic() + 480
            while time.monotonic() < deadline:
                status = (await client.get(
                    f"/v1/runtime/sessions/{session_id}", headers={"Authorization": headers["Authorization"]}
                )).json()["session"]
                if status["status"] == "running":
                    break
                if status["status"] in ("failed", "interrupted", "stopped"):
                    raise RuntimeError(f"Runtime session failed: {status}")
                await asyncio.sleep(2)
            else:
                raise TimeoutError("Runtime session did not reach running state.")
            stream_url = args.base_url.replace("http://", "ws://").replace("https://", "wss://")
            stream_url += f"/v1/runtime/sessions/{session_id}/stream"
            async with websockets.connect(
                stream_url, max_size=8 * 1024 * 1024, open_timeout=20,
            ) as socket:
                await socket.send(json.dumps({"type": "auth", "token": token}))
                authenticated = False
                frame = None
                for _ in range(30):
                    message = await asyncio.wait_for(socket.recv(), timeout=30)
                    if isinstance(message, str):
                        control = json.loads(message)
                        if control.get("type") == "auth_ack":
                            authenticated = True
                        elif control.get("type") == "input_error":
                            raise RuntimeError(f"Runtime rejected WebSocket input: {control}")
                        continue
                    if isinstance(message, bytes):
                        frame = message
                        break
                if not authenticated:
                    raise RuntimeError("Runtime WebSocket did not acknowledge the Identity token.")
                if not frame or not frame.startswith(b"\xff\xd8"):
                    raise RuntimeError("Runtime did not stream a valid JPEG screen frame.")
                Path(args.screenshot).parent.mkdir(parents=True, exist_ok=True)
                Path(args.screenshot).write_bytes(frame)
                async def wait_for_input_ack(action: str) -> dict:
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        message = await asyncio.wait_for(socket.recv(), timeout=15)
                        if isinstance(message, bytes):
                            continue
                        payload = json.loads(message)
                        if payload.get("type") == "input_error":
                            raise RuntimeError(f"Runtime rejected {action}: {payload}")
                        if payload.get("type") == "input_ack" and payload.get("action") == action:
                            return payload
                    raise TimeoutError(f"Runtime did not acknowledge {action} input.")

                await socket.send(json.dumps({"type": "tap", "x": 0.5, "y": 0.55}))
                await wait_for_input_ack("tap")
                await socket.send(json.dumps({
                    "type": "swipe", "x1": 0.5, "y1": 0.75,
                    "x2": 0.5, "y2": 0.3, "duration_ms": 350,
                }))
                await wait_for_input_ack("swipe")
            print("RUNTIME_E2E_SUCCESS apk_installed=1 activity_started=1 screenshot=1 tap=1 swipe=1")
        finally:
            await client.delete(
                f"/v1/runtime/sessions/{session_id}",
                headers={"Authorization": headers["Authorization"]},
            )


if __name__ == "__main__":
    asyncio.run(main())
