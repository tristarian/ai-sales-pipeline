"""Database access and forward-only SQL migrations.

Migrations are plain SQL files applied in filename order and recorded in
``schema_migrations``. The roles ``admin``, ``member`` and ``agent_readonly``
are created by the first migration; they are cluster-wide, so the migration
creates them only when absent.
"""

from __future__ import annotations

from importlib import resources

import psycopg
from psycopg.rows import dict_row


def connect(dsn: str, *, autocommit: bool = False) -> psycopg.Connection:
    """Open a connection returning dict rows."""
    return psycopg.connect(dsn, autocommit=autocommit, row_factory=dict_row)


def migration_files() -> list[tuple[str, str]]:
    root = resources.files("ai_sales_pipeline").joinpath("schema", "migrations")
    files = sorted((p for p in root.iterdir() if p.name.endswith(".sql")), key=lambda p: p.name)
    return [(p.name, p.read_text(encoding="utf-8")) for p in files]


def migrate(dsn: str) -> list[str]:
    """Apply every pending migration; return the names applied this run."""
    applied: list[str] = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "create table if not exists schema_migrations ("
            "name text primary key, applied_at timestamptz not null default now())"
        )
        done = {r[0] for r in conn.execute("select name from schema_migrations")}
        for name, sql in migration_files():
            if name in done:
                continue
            with conn.transaction():
                conn.execute(sql)
                conn.execute("insert into schema_migrations (name) values (%s)", (name,))
            applied.append(name)
    return applied


def set_actor(conn: psycopg.Connection, actor: str) -> None:
    """Record who is acting; the activity triggers read ``app.actor``."""
    conn.execute("select set_config('app.actor', %s, false)", (actor,))
