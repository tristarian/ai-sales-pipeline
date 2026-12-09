"""One short connection per request, run as the signed-in person's database role so row-level security applies."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

import psycopg

ROLES = ("admin", "member")


def rows(cur: psycopg.Cursor) -> list[dict[str, Any]]:
    names = [d.name for d in cur.description or []]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def one(cur: psycopg.Cursor) -> dict[str, Any] | None:
    got = rows(cur)
    return got[0] if got else None


@contextmanager
def connection(dsn: str, role: str, actor: str, timezone: str = "UTC") -> Iterator[psycopg.Connection]:
    """Open a connection, become ``role``, record ``actor`` for the activity log; commit on success, roll back on error."""
    if role not in ROLES:
        raise ValueError(f"unknown database role {role!r}")
    conn = psycopg.connect(dsn)
    try:
        conn.execute(f"set role {role}")
        conn.execute("select set_config('app.actor', %s, false)", (actor,))
        conn.execute("select set_config('TimeZone', %s, false)", (timezone,))
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
