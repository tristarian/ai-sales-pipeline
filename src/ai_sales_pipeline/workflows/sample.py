"""Sample workflow: a deal changes stage -> log it and create a follow-up task.

Small on purpose: it shows each part of the plug-in shape and nothing else.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import psycopg

from .base import AIStep, Decision, RunContext, Trigger, Workflow, approve, needs_human, reject

FOLLOW_UP_DAYS = {"lead": 2, "qualified": 2, "proposal": 3, "negotiation": 2, "won": 1, "lost": 7}
MAX_TITLE = 160


def reads(conn: psycopg.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute(
        "select d.title, d.stage, d.value, d.owner, o.name from deals d "
        "join organizations o on o.id = d.organization_id where d.id = %s::uuid",
        (payload["deal_id"],),
    ).fetchone()
    if row is None:
        raise LookupError(f"deal {payload['deal_id']} not found")
    return {"deal": {"title": row[0], "stage": row[1], "value": str(row[2]), "owner": row[3], "organization": row[4]}}


def build_prompt(r: dict[str, Any]) -> str:
    d = r["deal"]
    return (
        f"Deal: {d['title']} ({d['organization']}), value {d['value']}, now in stage '{d['stage']}'.\n"
        "Write one short follow-up task title (under 120 characters) for the deal owner."
    )


def review(ctx: RunContext) -> Decision:
    text = (ctx.ai or "").strip()
    if not text:
        return reject("the model returned an empty suggestion")
    if len(text) > MAX_TITLE or "\n" in text:
        return needs_human("suggestion is long or multi-line; a person should confirm it")
    return approve()


def output(conn: psycopg.Connection, ctx: RunContext) -> dict[str, Any]:
    p = ctx.payload
    title = " ".join(str(ctx.ai).split())[:MAX_TITLE * 2]
    due = date.today() + timedelta(days=FOLLOW_UP_DAYS.get(p["to_stage"], 2))
    task_id = conn.execute(
        "insert into tasks (deal_id, title, due_date, assignee, source_run_id) "
        "values (%s::uuid, %s, %s, %s, %s) returning id",
        (p["deal_id"], title, due, ctx.reads["deal"]["owner"], ctx.run_id),
    ).fetchone()[0]
    activity_id = conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, actor, summary, detail) "
        "values ('workflow', 'deal', %s::uuid, %s::uuid, 'workflow:deal_stage_followup', %s, "
        "jsonb_build_object('run_id', %s::text, 'task_id', %s::text)) returning id",
        (p["deal_id"], p["deal_id"], f"Stage moved {p['from_stage']} -> {p['to_stage']}; follow-up task: {title}",
         str(ctx.run_id), str(task_id)),
    ).fetchone()[0]
    return {"task_id": str(task_id), "activity_id": str(activity_id)}


deal_stage_followup = Workflow(
    name="deal_stage_followup",
    description="Deal stage changed: log it and create a follow-up task.",
    trigger=Trigger("deal.stage_changed", {"deal_id": str, "from_stage": str, "to_stage": str}),
    trigger_label="Deal changes stage",
    reads=reads,
    ai_step=AIStep(system="You write one-line follow-up task titles for a small sales team.", build_prompt=build_prompt),
    review=review,
    output=output,
)
