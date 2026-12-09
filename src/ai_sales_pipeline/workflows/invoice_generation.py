"""Invoice generation workflow: a deal moves to won -> read the deal, the accepted proposal's line items and the
organization -> (no model call) -> review the arithmetic -> store a DRAFT invoice in the review queue.

Nothing is exported or sent from here: the PDF exists only after a person approves the draft, and the email goes
through the outbox (``billing.mailing``, ``outbox``) after a second approval.

Trigger event ``deal.stage_changed`` (the same event every stage-change workflow listens to). A change to any stage
other than won, and a deal that has already left won, are recorded as a skipped run, not as work. A deal that reaches
won twice is invoiced once: the second run finds the live invoice and skips, and the database holds the same rule
(one live invoice per deal).

A deal with no approved proposal, or a proposal with no line items, fails the run (recorded with its error; ``requeue``
it once the proposal is fixed). The stage change itself is never affected: it was committed before any run started.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg

from ..billing import PAYMENT_TERMS_DAYS
from ..billing.build import build_invoice
from ..billing.inputs import load_inputs
from .base import Decision, RunContext, Trigger, Workflow, approve, reject
from .engine import jsonb


def reads(conn: psycopg.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    if payload["to_stage"] != "won":
        return {"skip": f"stage change to {payload['to_stage']} is not a win"}
    stage = conn.execute("select stage from deals where id = %s::uuid", (payload["deal_id"],)).fetchone()
    if stage is None:
        raise LookupError(f"deal {payload['deal_id']} not found")
    if stage[0] != "won":
        return {"skip": f"deal is no longer won (it is {stage[0]})"}
    return {"inputs": load_inputs(conn, payload["deal_id"])}


def review(ctx: RunContext) -> Decision:
    if "skip" in ctx.reads:
        return approve()
    total = sum(ln.amount for ln in ctx.reads["inputs"].lines)
    if total <= 0:
        return reject("the line items add up to nothing: there is nothing to invoice")
    return approve()


def output(conn: psycopg.Connection, ctx: RunContext) -> dict[str, Any]:
    if "skip" in ctx.reads:
        return {"skipped": ctx.reads["skip"]}
    inp = ctx.reads["inputs"]
    conn.execute("select id from deals where id = %s for update", (inp.deal_id,))  # two runs for one deal take turns
    live = conn.execute("select id, number from invoices where deal_id = %s and status in ('draft', 'approved', 'sent')",
                        (inp.deal_id,)).fetchone()
    if live:
        return {"skipped": f"already invoiced ({live[1]})", "invoice_id": str(live[0])}
    issue = date.today()
    number = conn.execute("select next_invoice_number(%s)", (issue.year,)).fetchone()[0]
    d = build_invoice(inp, number=number, issue_date=issue, terms_days=PAYMENT_TERMS_DAYS)
    inv_id = conn.execute(
        "insert into invoices (deal_id, organization_id, proposal_id, number, issue_date, due_date, currency, lines, total, body, "
        "flags, sources, run_id, created_by) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
        (inp.deal_id, inp.organization_id, inp.proposal_id, d.number, d.issue_date, d.due_date, d.currency, jsonb(d.lines), d.total,
         d.body, jsonb(d.flags), jsonb(d.sources), ctx.run_id, "workflow:invoice_generation")).fetchone()[0]
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, organization_id, actor, summary, detail) "
        "values ('workflow', 'invoice', %s, %s, %s, 'workflow:invoice_generation', %s, "
        "jsonb_build_object('run_id', %s::text, 'number', %s::text, 'flags', %s::int))",
        (inv_id, inp.deal_id, inp.organization_id, f"Drafted invoice {d.number}; {len(d.flags)} flag(s) to resolve",
         str(ctx.run_id), d.number, len(d.flags)))
    return {"invoice_id": str(inv_id), "number": d.number, "status": "draft", "flags": len(d.flags)}


invoice_generation = Workflow(
    name="invoice_generation",
    description="A deal is won: draft an invoice from the accepted proposal's line items, trace every figure to a source "
                "(flag the rest), and store it for review. Nothing is exported or sent from here.",
    trigger=Trigger("deal.stage_changed", {"deal_id": str, "from_stage": str, "to_stage": str}),
    trigger_label="Deal moves to Won",
    reads=reads,
    ai_step=None,
    review=review,
    output=output,
)
