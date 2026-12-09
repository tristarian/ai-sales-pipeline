"""Triggering and review: validate an event, queue runs, resolve human reviews."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from .base import Workflow
from .registry import Registry


class UnknownTrigger(ValueError):
    """No registered workflow listens for this event."""


class InvalidPayload(ValueError):
    """The payload is missing a required field or has the wrong type."""


def jsonb(obj: Any) -> Jsonb:
    return Jsonb(obj, dumps=lambda o: json.dumps(o, default=str))


def validate_payload(workflow: Workflow, payload: dict[str, Any]) -> None:
    for key, typ in workflow.trigger.required.items():
        if key not in payload:
            raise InvalidPayload(f"{workflow.name}: payload is missing {key!r}")
        if not isinstance(payload[key], typ) or isinstance(payload[key], bool) and typ is not bool:
            raise InvalidPayload(f"{workflow.name}: payload field {key!r} must be {typ.__name__}")


def emit(conn: psycopg.Connection, registry: Registry, event: str, payload: dict[str, Any],
         trigger_key: str | None = None) -> list[UUID]:
    """Queue one run per workflow listening for ``event``. Refuses unknown events and bad payloads
    before anything is written. The same (workflow, trigger_key) is queued once."""
    listeners = registry.workflows_for(event)
    if not listeners:
        raise UnknownTrigger(f"no workflow is registered for event {event!r}")
    for wf in listeners:
        validate_payload(wf, payload)
    ids: list[UUID] = []
    with conn.transaction():
        for wf in listeners:
            row = conn.execute(
                "insert into workflow_runs (workflow, trigger_event, trigger_key, payload) "
                "values (%s, %s, %s, %s) on conflict (workflow, trigger_key) do nothing returning id",
                (wf.name, event, trigger_key, jsonb(payload)),
            ).fetchone()
            if row:
                ids.append(row[0])
    return ids


def emit_pending_stage_changes(conn: psycopg.Connection, registry: Registry, since: Any = None) -> int:
    """Turn stage_change activities into ``deal.stage_changed`` events. Safe to call repeatedly:
    each activity is queued once per workflow."""
    if not registry.workflows_for("deal.stage_changed"):
        return 0
    rows = conn.execute(
        "select id, deal_id, detail ->> 'from', detail ->> 'to' from activities "
        "where kind = 'stage_change' and deal_id is not null and (%s::timestamptz is null or occurred_at >= %s) "
        "order by occurred_at, id",
        (since, since),
    ).fetchall()
    queued = 0
    for act_id, deal_id, frm, to in rows:
        queued += len(emit(
            conn, registry, "deal.stage_changed",
            {"deal_id": str(deal_id), "from_stage": frm, "to_stage": to, "activity_id": str(act_id)},
            trigger_key=str(act_id),
        ))
    return queued


def requeue(conn: psycopg.Connection, run_id: UUID) -> None:
    """Put a failed run back on the queue. Only failed runs can be requeued."""
    row = conn.execute(
        "update workflow_runs set status = 'queued', queued_at = now() where id = %s and status = 'failed' returning id",
        (run_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"run {run_id} is not in the failed state")


def resolve_review(conn: psycopg.Connection, registry: Registry, run_id: UUID, *, approve: bool, reviewer: str) -> str:
    """A person approves or rejects a run that is awaiting review. Returns the new status."""
    from .runner import finish_with_output  # local import: runner imports this module

    with conn.transaction():
        row = conn.execute(
            "select workflow, payload, review, steps from workflow_runs where id = %s and status = 'awaiting_review' for update",
            (run_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"run {run_id} is not awaiting review")
        name, payload, review, steps = row
        review = {**review, "reviewer": reviewer, "resolution": "approved" if approve else "rejected"}
        if not approve:
            conn.execute(
                "update workflow_runs set status = 'rejected', review = %s, finished_at = now() where id = %s",
                (jsonb(review), run_id),
            )
            return "rejected"
    wf = registry.get(name)
    return finish_with_output(conn, wf, run_id, payload, steps, review)
