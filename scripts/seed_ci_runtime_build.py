#!/usr/bin/env python3
"""Seed a real owner-scoped Android Build Service artifact for KVM CI E2E."""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "android-build"))

import app as build_service  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apk", required=True)
    parser.add_argument("--build-id", default="ci-runtime-build")
    parser.add_argument("--project-id", default="ci-runtime-project")
    parser.add_argument("--version-id", default="ci-runtime-version")
    parser.add_argument("--owner-id", default="ci-runtime-owner")
    args = parser.parse_args()

    source = Path(args.apk)
    if not source.is_file() or source.stat().st_size <= 0:
        raise SystemExit("A non-empty APK is required.")
    target = Path(build_service.DATA_ROOT) / args.build_id / "output" / "app-debug.apk"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)

    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    sha256 = digest.hexdigest()
    size = target.stat().st_size
    now = int(time.time())

    build_service.init_db()
    with build_service.db() as conn:
        conn.execute("DELETE FROM android_builds WHERE id=?", (args.build_id,))
        conn.execute(
            """INSERT INTO android_builds
               (id,owner_id,project_id,project_version_id,variant,state,job_name,
                artifact_name,artifact_sha256,artifact_size,error_message,created_at,
                started_at,finished_at,updated_at)
               VALUES(?,?,?,?,?,'succeeded',?,?,?,?,NULL,?,?,?,?)""",
            (args.build_id, args.owner_id, args.project_id, args.version_id, "debug",
             "ci-runtime-seed", "app-debug.apk", sha256, size, now, now, now, now),
        )
    print(f"SEEDED_BUILD id={args.build_id} project={args.project_id} size={size} sha256={sha256}")


if __name__ == "__main__":
    main()
