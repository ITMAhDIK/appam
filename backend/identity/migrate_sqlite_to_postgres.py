"""One-time, idempotent migration from the previous Identity SQLite volume to PostgreSQL."""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import psycopg


TABLES = (
    "users",
    "verification_challenges",
    "refresh_tokens",
    "login_attempts",
    "password_reset_challenges",
)
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _columns(source: sqlite3.Connection, table: str) -> list[str]:
    if not IDENTIFIER.fullmatch(table):
        raise ValueError(f"Unsafe table name: {table}")
    return [row["name"] for row in source.execute(f'PRAGMA table_info("{table}")')]


def migrate_sqlite_to_postgres(source_path: str | Path, database_url: str) -> dict[str, Any]:
    source_path = Path(source_path)
    if not source_path.is_file():
        return {"status": "skipped", "reason": "legacy SQLite database does not exist", "counts": {}}
    if not database_url.startswith(("postgres://", "postgresql://")):
        raise RuntimeError("IDENTITY_DATABASE_URL must point to PostgreSQL.")

    # The legacy volume is intentionally mounted read-only. Copy the database and
    # any SQLite sidecars to a writable temporary directory before opening it.
    temporary_directory = tempfile.TemporaryDirectory(prefix="appam-identity-migration-")
    local_source_path = Path(temporary_directory.name) / source_path.name
    shutil.copy2(source_path, local_source_path)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(source_path) + suffix)
        if sidecar.is_file():
            shutil.copy2(sidecar, Path(str(local_source_path) + suffix))

    source = sqlite3.connect(str(local_source_path))
    source.row_factory = sqlite3.Row
    source.execute("PRAGMA query_only = ON")
    try:
        available = {
            row["name"] for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "users" not in available or "roles" not in available or "user_roles" not in available:
            raise RuntimeError("The legacy SQLite database is missing required Identity tables.")

        with psycopg.connect(database_url) as target:
            with target.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS identity_data_migrations (
                        migration_key TEXT PRIMARY KEY,
                        source_path TEXT NOT NULL,
                        migrated_at BIGINT NOT NULL,
                        counts_json JSONB NOT NULL
                    )
                """)
                cursor.execute(
                    "SELECT migration_key FROM identity_data_migrations WHERE migration_key=%s",
                    ("legacy-sqlite-identity-v1",),
                )
                if cursor.fetchone():
                    return {"status": "already_migrated", "counts": {}}

                cursor.execute("SELECT COUNT(*) FROM users")
                if cursor.fetchone()[0] != 0:
                    raise RuntimeError(
                        "Target PostgreSQL already contains users. Refusing to merge legacy accounts automatically."
                    )

                # Map role IDs by role name; PostgreSQL may have seeded its own role IDs already.
                role_map: dict[int, int] = {}
                for role in source.execute('SELECT id,name FROM "roles"').fetchall():
                    cursor.execute(
                        "INSERT INTO roles(name) VALUES (%s) ON CONFLICT(name) DO NOTHING",
                        (role["name"],),
                    )
                    cursor.execute("SELECT id FROM roles WHERE name=%s", (role["name"],))
                    destination = cursor.fetchone()
                    if not destination:
                        raise RuntimeError(f"Could not map legacy role: {role['name']}")
                    role_map[int(role["id"])] = int(destination[0])

                counts: dict[str, int] = {"roles": len(role_map)}
                ordered_tables = ("users", "user_roles", *TABLES[1:])
                for table in ordered_tables:
                    if table not in available:
                        counts[table] = 0
                        continue
                    columns = _columns(source, table)
                    if not columns:
                        counts[table] = 0
                        continue
                    safe_columns = []
                    for column in columns:
                        if not IDENTIFIER.fullmatch(column):
                            raise RuntimeError(f"Unexpected column in legacy table {table}: {column}")
                        safe_columns.append(f'"{column}"')
                    rows = source.execute(f'SELECT {", ".join(safe_columns)} FROM "{table}"').fetchall()
                    values = []
                    for row in rows:
                        item = dict(row)
                        if table == "user_roles":
                            old_role_id = int(item["role_id"])
                            if old_role_id not in role_map:
                                raise RuntimeError(f"Unknown legacy role ID: {old_role_id}")
                            item["role_id"] = role_map[old_role_id]
                        values.append(tuple(item[column] for column in columns))
                    if values:
                        placeholders = ", ".join(["%s"] * len(columns))
                        insert = (
                            f'INSERT INTO "{table}" ({", ".join(safe_columns)}) '
                            f"VALUES ({placeholders}) ON CONFLICT DO NOTHING"
                        )
                        cursor.executemany(insert, values)
                    counts[table] = len(values)

                cursor.execute("""
                    SELECT setval(
                        pg_get_serial_sequence('roles', 'id'),
                        GREATEST(COALESCE((SELECT MAX(id) FROM roles), 1), 1),
                        true
                    )
                """)
                import json
                import time
                cursor.execute(
                    """INSERT INTO identity_data_migrations(
                           migration_key, source_path, migrated_at, counts_json
                       ) VALUES (%s, %s, %s, %s::jsonb)""",
                    (
                        "legacy-sqlite-identity-v1",
                        str(source_path),
                        int(time.time()),
                        json.dumps(counts, sort_keys=True),
                    ),
                )
            target.commit()
        return {"status": "migrated", "counts": counts}
    finally:
        source.close()
        temporary_directory.cleanup()


def main() -> int:
    source_path = os.getenv("IDENTITY_LEGACY_DATABASE_PATH", "/legacy-data/identity.sqlite3")
    database_url = os.getenv("IDENTITY_DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("Set IDENTITY_DATABASE_URL before running the migration.")
    # The Compose migration job runs before the Identity API is started, so it
    # must create the target schema and seed the role catalogue itself.
    from app import init_db

    init_db()
    result = migrate_sqlite_to_postgres(source_path, database_url)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
