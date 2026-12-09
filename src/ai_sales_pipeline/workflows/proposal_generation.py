"""Proposal generation workflow: a proposal is requested for a deal -> read the verified deal fields and the
fields extracted from its documents -> the model writes the ``ai`` slots of a template from them -> every figure
is traced or flagged -> the result is stored as a DRAFT in the review queue. Nothing is sent from here.

Trigger event ``proposal.requested`` with payload ``{"deal_id": <uuid string>, "template": <name, optional>}``.
"""

from __future__ import annotations

from typing import Any

import psycopg

from ..billing.derive import derive_line_items, fees_section
from ..proposals.generate import SYSTEM_PROMPT, assemble, build_prompt, parse_answer
from ..proposals.sources import load_sources
from ..proposals.templates import load_template
from .base import AIStep, Decision, RunContext, Trigger, Workflow, approve, reject
from .engine import jsonb

DEFAULT_TEMPLATE = "standard"


def reads(conn: psycopg.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    template = load_template(payload.get("template") or DEFAULT_TEMPLATE)
    return {"deal_id": payload["deal_id"], "template": template, "sources": load_sources(conn, payload["deal_id"])}


def build(reads_: dict[str, Any]) -> str:
    return build_prompt(reads_["template"], reads_["sources"])


def review(ctx: RunContext) -> Decision:
    if not isinstance(ctx.ai, dict) or not isinstance(ctx.ai.get("slots"), dict):
        return reject("the model returned no slots object")
    return approve()


def output(conn: psycopg.Connection, ctx: RunContext) -> dict[str, Any]:
    r = ctx.reads
    template, sources = r["template"], r["sources"]
    built = assemble(template, sources, ctx.ai)
    currency = conn.execute("select currency from deals where id = %s", (r["deal_id"],)).fetchone()[0]
    specs = derive_line_items(sources, currency)
    fees, fee_flags = fees_section(specs, sources, currency)
    built.body = built.body.rstrip("\n") + "\n\n" + fees
    built.flags = built.flags + fee_flags
    deal_title = sources["deal.title"].text
    value = sources["deal.value"].value["amount"] if "deal.value" in sources else None
    proposal_id = conn.execute(
        "insert into proposals (deal_id, title, status, body, total_value, created_by, template, slots, flags, sources, run_id) "
        "values (%s,%s,'draft',%s,%s,%s,%s,%s,%s,%s,%s) returning id",
        (r["deal_id"], f"{template.title}: {deal_title}", built.body, value, "workflow:proposal_generation",
         template.name, jsonb(built.slots), jsonb(built.flags), jsonb(built.sources), ctx.run_id)).fetchone()[0]
    for pos, ln in enumerate(specs, start=1):
        conn.execute(
            "insert into proposal_line_items (proposal_id, position, description, quantity, unit_price, flag, source_ids) "
            "values (%s,%s,%s,%s,%s,%s,%s)",
            (proposal_id, pos, ln.description, ln.quantity, ln.unit_price, ln.flag, jsonb(ln.source_ids)))
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, actor, summary, detail) "
        "values ('workflow', 'proposal', %s, %s::uuid, 'workflow:proposal_generation', %s, "
        "jsonb_build_object('run_id', %s::text, 'flags', %s::int))",
        (proposal_id, r["deal_id"], f"Drafted proposal from template {template.name}; {len(built.flags)} flag(s) to resolve",
         str(ctx.run_id), len(built.flags)))
    return {"proposal_id": str(proposal_id), "status": "draft", "flags": len(built.flags),
            "missing": [n for n, s in built.slots.items() if s["status"] == "missing"]}


proposal_generation = Workflow(
    name="proposal_generation",
    description="A proposal is requested for a deal: fill a template from verified fields, flag every untraced figure, "
                "store a draft for review.",
    trigger=Trigger("proposal.requested", {"deal_id": str}),
    trigger_label="Proposal requested",
    reads=reads,
    ai_step=AIStep(system=SYSTEM_PROMPT, build_prompt=build, parse=parse_answer),
    review=review,
    output=output,
)
