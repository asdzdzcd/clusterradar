"""PostgreSQL access with psycopg 3. Plain SQL, one connection per unit of work."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .config import get_settings

INGEST_LOCK_ID = 4_201_337  # pg advisory lock: only one job talks to EDGAR at a time
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


@contextmanager
def connect(database_url: str | None = None, *, autocommit: bool = False) -> Iterator[psycopg.Connection]:
    """Open a connection. Without autocommit it commits on success and rolls back on error;
    with autocommit, wrap each unit of work in `connection.transaction()`."""
    url = database_url or get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL (or DB_SECRET_ARN) is not configured")
    with psycopg.connect(url, row_factory=dict_row, autocommit=autocommit) as connection:
        yield connection


def apply_schema(connection: psycopg.Connection) -> None:
    connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
