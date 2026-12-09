"""Document extraction workflow: a document is uploaded -> read it -> the model fills the fixed schema ->
every field is checked against the lines it cites -> store the verified fields, merge the deal, ask about gaps.

Trigger event ``document.uploaded`` with payload ``{"document_id": <uuid string>}``.
"""

from __future__ import annotations

import os
from typing import Any

import psycopg

from ..documents.extract import SYSTEM_PROMPT, ExtractionError, build_prompt, parse_answer
from ..documents.render import split_lines
from ..documents.store import refresh_deal, save_extraction
from ..documents.verify import verify
from ..model import DEFAULT_MODEL
from .base import AIStep, Decision, RunContext, Trigger, Workflow, approve, reject


def reads(conn: psycopg.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute(
        "select id, deal_id, title, content, status from documents where id = %s::uuid", (payload["document_id"],)).fetchone()
    if row is None:
        raise LookupError(f"document {payload['document_id']} not found")
    if row[4] != "ready":
        raise ValueError(f"document {payload['document_id']} is {row[4]}, not ready for extraction")
    return {"document": {"id": str(row[0]), "deal_id": str(row[1]) if row[1] else None, "title": row[2], "content": row[3]}}


def build(reads_: dict[str, Any]) -> str:
    d = reads_["document"]
    return build_prompt(split_lines(d["content"]), d["title"] or "")


def review(ctx: RunContext) -> Decision:
    if not isinstance(ctx.ai, dict):
        return reject("the model returned no object")
    return approve()


def output(conn: psycopg.Connection, ctx: RunContext) -> dict[str, Any]:
    d = ctx.reads["document"]
    verified = verify(split_lines(d["content"]), ctx.ai)
    ext_id = save_extraction(conn, document_id=d["id"], deal_id=d["deal_id"], run_id=ctx.run_id, model=os.environ.get("ASP_MODEL", DEFAULT_MODEL),
                             verified=verified)
    merged = None
    if d["deal_id"]:
        merged = refresh_deal(conn, d["deal_id"], ctx.run_id)
    kept = sorted(verified.fields)
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, actor, summary, detail) "
        "values ('workflow', 'document', %s::uuid, %s::uuid, 'workflow:document_extraction', %s, "
        "jsonb_build_object('run_id', %s::text, 'extraction_id', %s::text, 'fields', %s::text, 'dropped', %s::int))",
        (d["id"], d["deal_id"], f"Extracted {len(kept)} field(s) from {d['title'] or 'document'}; "
         f"{len(verified.dropped)} claim(s) dropped for lack of evidence", str(ctx.run_id), str(ext_id),
         ",".join(kept), len(verified.dropped)))
    missing = [n for n, m in (merged or {}).items() if not m["found"]]
    return {"extraction_id": str(ext_id), "fields": kept, "dropped": len(verified.dropped), "deal_missing": missing}


document_extraction = Workflow(
    name="document_extraction",
    description="A document is uploaded: fill the fixed schema with cited fields, merge the deal, ask about what is missing.",
    trigger=Trigger("document.uploaded", {"document_id": str}),
    trigger_label="Document uploaded",
    reads=reads,
    ai_step=AIStep(system=SYSTEM_PROMPT, build_prompt=build, parse=parse_answer),
    review=review,
    output=output,
)
