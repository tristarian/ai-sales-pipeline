"""Tasks and reminders. A task may carry a due date and a reminder time; ``due_reminders`` hands back each reminder
once and records that it fired. Every change is written to the activity log."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import psycopg

from . import FollowupError

COLUMNS = "id, deal_id, contact_id, title, status, due_date, assignee, remind_at, reminded_at, sequence_id, created_at, completed_at"


def _rows(cur) -> list[dict[str, Any]]:
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _log(conn: psycopg.Connection, task_id: Any, deal_id: Any, contact_id: Any, actor: str, summary: str, **detail: Any) -> None:
    import json
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, contact_id, actor, summary, detail) "
        "values ('workflow', 'task', %s, %s, %s, %s, %s, %s::jsonb)",
        (task_id, deal_id, contact_id, actor, summary, json.dumps({"task_id": str(task_id), **detail}, default=str)))


def create_task(conn: psycopg.Connection, *, title: str, actor: str, due_date: date | None = None, remind_at: datetime | None = None,
                deal_id: Any = None, contact_id: Any = None, assignee: str | None = None, sequence_id: Any = None) -> Any:
    if not title.strip():
        raise FollowupError("a task needs a title")
    with conn.transaction():
        tid = conn.execute(
            "insert into tasks (title, due_date, remind_at, deal_id, contact_id, assignee, sequence_id, created_by) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s) returning id",
            (title.strip(), due_date, remind_at, deal_id, contact_id, assignee, sequence_id, actor)).fetchone()[0]
        _log(conn, tid, deal_id, contact_id, actor, f"Task created: {title.strip()}", due_date=due_date)
    return tid


def _finish(conn: psycopg.Connection, task_id: Any, actor: str, status: str, word: str) -> None:
    with conn.transaction():
        row = conn.execute(
            "update tasks set status = %s, completed_at = case when %s = 'done' then now() else completed_at end "
            "where id = %s and status = 'open' returning deal_id, contact_id, title", (status, status, task_id)).fetchone()
        if row is None:
            raise FollowupError(f"task {task_id} is not open")
        _log(conn, task_id, row[0], row[1], actor, f"Task {word}: {row[2]}")


def complete_task(conn: psycopg.Connection, task_id: Any, actor: str) -> None:
    _finish(conn, task_id, actor, "done", "completed")


def cancel_task(conn: psycopg.Connection, task_id: Any, actor: str) -> None:
    _finish(conn, task_id, actor, "cancelled", "cancelled")


def open_tasks(conn: psycopg.Connection, due_by: date | None = None) -> list[dict[str, Any]]:
    """Open tasks, oldest due first; with ``due_by`` only those due on or before that day."""
    cur = conn.execute(
        f"select {COLUMNS} from tasks where status = 'open' and (%s::date is null or due_date <= %s::date) "
        "order by due_date nulls last, created_at, id", (due_by, due_by))
    return _rows(cur)


def due_reminders(conn: psycopg.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """Open tasks whose reminder time has come and that have not been reminded. Each is returned once."""
    now = now or datetime.now(UTC)
    with conn.transaction():
        cur = conn.execute(
            f"update tasks set reminded_at = %s where id in (select id from tasks where status = 'open' and reminded_at is null "
            f"and remind_at is not null and remind_at <= %s for update skip locked) returning {COLUMNS}", (now, now))
        fired = sorted(_rows(cur), key=lambda r: (r["remind_at"], str(r["id"])))
        for t in fired:
            _log(conn, t["id"], t["deal_id"], t["contact_id"], "reminder", f"Reminder: {t['title']}")
    return fired
