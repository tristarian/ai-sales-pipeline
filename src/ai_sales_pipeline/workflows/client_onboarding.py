"""Client onboarding workflow: a deal moves to won -> read the deal and its primary contact -> (no model call) -> review ->
create the checklist (tasks, through the P4 tasks module) and a pending welcome email drafted from a template.

The welcome email is only drafted. It is sent by the outbox after a person approves it, through the P4 SMTP sender.
A contact with no usable email address parks the run for a person (``needs_human``); if they approve it, the checklist is
created without an email and a task asks for the address. A deal is onboarded once: the second run for the same deal skips.

Trigger event ``deal.stage_changed``; any stage but won is recorded as a skipped run.
"""

from __future__ import annotations

from typing import Any

import psycopg

from ..onboarding.create import create_onboarding, deal_context
from .base import Decision, RunContext, Trigger, Workflow, approve, needs_human


def reads(conn: psycopg.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    if payload["to_stage"] != "won":
        return {"skip": f"stage change to {payload['to_stage']} is not a win"}
    d = deal_context(conn, payload["deal_id"])
    if d["stage"] != "won":
        return {"skip": f"deal is no longer won (it is {d['stage']})"}
    done = conn.execute("select 1 from onboardings where deal_id = %s::uuid", (payload["deal_id"],)).fetchone()
    if done:
        return {"skip": "already onboarded"}
    return {"deal": {"email": d["email"], "owner": d["owner"]}}


def review(ctx: RunContext) -> Decision:
    if "skip" in ctx.reads or ctx.reads["deal"]["email"]:
        return approve()
    return needs_human("the primary contact has no usable email address; a person should confirm onboarding without a welcome email")


def output(conn: psycopg.Connection, ctx: RunContext) -> dict[str, Any]:
    if "skip" in ctx.reads:
        return {"skipped": ctx.reads["skip"]}
    made = create_onboarding(conn, ctx.payload["deal_id"], run_id=ctx.run_id)
    return made if made is not None else {"skipped": "already onboarded"}


client_onboarding = Workflow(
    name="client_onboarding",
    description="A deal is won: create the onboarding checklist as tasks and draft a welcome email from a template. "
                "The email is sent only after a person approves it.",
    trigger=Trigger("deal.stage_changed", {"deal_id": str, "from_stage": str, "to_stage": str}),
    trigger_label="Deal moves to Won",
    reads=reads,
    ai_step=None,
    review=review,
    output=output,
)
