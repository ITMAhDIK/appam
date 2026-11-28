"""Small DB-API adapter for Identity: PostgreSQL in deployment, SQLite in tests/local dev."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any


class HybridRow(dict):
    """Mapping row that also supports SQLite-style positional indexing."""
    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def _postgres_row_factory(cursor):
    # psycopg invokes the row factory for command statements (BEGIN, DDL,
    # INSERT/UPDATE without RETURNING) where cursor.description is None.
    if cursor.description is None:
        return tuple
    columns = [column.name for column in cursor.description]

    def make_row(values):
        return HybridRow(zip(columns, values))

    return make_row


class DatabaseConnection:
    def __init__(self, connection, *, is_postgres: bool):
        self.raw = connection
        self.is_postgres = is_postgres
        self._in_transaction = False

    def execute(self, statement: str, parameters=None):
        if not self.is_postgres:
            return self.raw.execute(statement, () if parameters is None else parameters)

        normalized = statement.strip()
        if normalized.upper() == "BEGIN IMMEDIATE":
            if not self._in_transaction:
                self.raw.execute("BEGIN")
                self._in_transaction = True
            return self.raw.execute("SELECT 1")

        if not self._in_transaction:
            self.raw.execute("BEGIN")
            self._in_transaction = True

        sql = statement.replace("?", "%s")
        ignored_insert = bool(re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", sql, re.I))
        if ignored_insert:
            sql = re.sub(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", sql, count=1, flags=re.I)
        sql = re.sub(
            r"GROUP_CONCAT\(\s*([^()]+?)\s*\)",
            r"STRING_AGG(\1, ',')",
            sql,
            flags=re.I,
        )
        if ignored_insert and "ON CONFLICT" not in sql.upper():
            sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        return self.raw.execute(sql, () if parameters is None else parameters)

    def executescript(self, script: str):
        if not self.is_postgres:
            return self.raw.executescript(script)
        result = None
        for statement in script.split(";"):
            if statement.strip():
                result = self.execute(statement)
        return result

    def commit(self):
        self.raw.commit()
        self._in_transaction = False

    def rollback(self):
        self.raw.rollback()
        self._in_transaction = False

    def close(self):
        self.raw.close()
        self._in_transaction = False

    def __getattr__(self, name):
        return getattr(self.raw, name)


def connect_database(*, database_url: str | None, database_path: str):
    """Use PostgreSQL when IDENTITY_DATABASE_URL is configured; otherwise SQLite."""
    dsn = (database_url or "").strip()
    if dsn:
        if not dsn.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("IDENTITY_DATABASE_URL must be a PostgreSQL connection URL.")
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("PostgreSQL support requires psycopg[binary].") from exc
        connection = psycopg.connect(
            dsn,
            autocommit=True,
            row_factory=_postgres_row_factory,
            connect_timeout=10,
        )
        return DatabaseConnection(connection, is_postgres=True)

    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 15000")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    return DatabaseConnection(connection, is_postgres=False)
