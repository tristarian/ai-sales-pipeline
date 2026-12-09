"""Writing extraction results and keeping the deal merge and the client questions in step.

All writes use insert, upsert and update only (the ``member`` role cannot delete): an extraction is an
append-only row, ``deal_facts`` is upserted, and a question that is no longer needed is cancelled, not removed.
"""

from __future__ import annotations

from typing import Any

import psycopg

from ..workflows.engine import jsonb
from . import FIELDS
from .merge import PARTIAL_DATE_QUESTIONS, QUESTIONS, merge_deal, missing_fields, partial_date_questions
from .verify import Verified


def save_extraction(conn: psycopg.Connection, *, document_id: Any, deal_id: Any, run_id: Any, model: str | None,
                    verified: Verified) -> Any:
    extraction_id = conn.execute(
        "insert into document_extractions (document_id, deal_id, run_id, model, dropped, suspicious_lines) "
        "values (%s,%s,%s,%s,%s,%s) returning id",
        (document_id, deal_id, run_id, model, jsonb(verified.dropped), jsonb(verified.suspicious_lines))).fetchone()[0]
    for name, f in verified.fields.items():
        conn.execute(
            "insert into extracted_fields (extraction_id, document_id, deal_id, field, value, citations) "
            "values (%s,%s,%s,%s,%s,%s)",
            (extraction_id, document_id, deal_id, name, jsonb(f.value), jsonb(f.citations)))
    return extraction_id


def current_extractions(conn: psycopg.Connection, deal_id: Any) -> list[dict[str, Any]]:
    """The newest extraction of every document of the deal, in the shape ``merge_deal`` takes."""
    docs = conn.execute(
        "select distinct on (e.document_id) e.id, e.document_id, d.uploaded_at "
        "from document_extractions e join documents d on d.id = e.document_id "
        "where d.deal_id = %s order by e.document_id, e.created_at desc, e.id desc", (deal_id,)).fetchall()
    out = []
    for ext_id, doc_id, when in docs:
        fields = {r[0]: {"value": r[1], "citations": r[2]} for r in conn.execute(
            "select field, value, citations from extracted_fields where extraction_id = %s", (ext_id,))}
        out.append({"document_id": str(doc_id), "when": when.isoformat(), "fields": fields})
    return out


def refresh_deal(conn: psycopg.Connection, deal_id: Any, run_id: Any) -> dict[str, Any]:
    """Recompute the deal merge, upsert deal_facts, open a question for each field still missing and cancel the
    question of each field now found."""
    merged = merge_deal(current_extractions(conn, deal_id))
    for name in FIELDS:
        m = merged[name]
        conn.execute(
            "insert into deal_facts (deal_id, field, found, value, source_document_id, citations, conflicts, merged_at) "
            "values (%s,%s,%s,%s,%s,%s,%s, now()) on conflict (deal_id, field) do update set "
            "found = excluded.found, value = excluded.value, source_document_id = excluded.source_document_id, "
            "citations = excluded.citations, conflicts = excluded.conflicts, merged_at = now()",
            (deal_id, name, m["found"], jsonb(m["value"]) if m["found"] else None, m["source_document_id"],
             jsonb(m["citations"]), jsonb(m["conflicts"])))
    owner = conn.execute("select owner from deals where id = %s", (deal_id,)).fetchone()[0]
    for name in missing_fields(merged):
        conn.execute(
            "insert into tasks (deal_id, title, assignee, source_run_id, missing_field) values (%s,%s,%s,%s,%s) "
            "on conflict (deal_id, missing_field) where status = 'open' and missing_field is not null do nothing",
            (deal_id, QUESTIONS[name], owner, run_id, name))
    wanted = partial_date_questions(merged)
    for name, question in wanted:
        conn.execute(
            "insert into tasks (deal_id, title, assignee, source_run_id, missing_field) values (%s,%s,%s,%s,%s) "
            "on conflict (deal_id, missing_field) where status = 'open' and missing_field is not null do nothing",
            (deal_id, question, owner, run_id, name))
    stale = [n for n in PARTIAL_DATE_QUESTIONS if n not in {w[0] for w in wanted}]
    conn.execute("update tasks set status = 'cancelled' where deal_id = %s and status = 'open' and missing_field = any(%s)",
                 (deal_id, stale))
    found = [n for n in FIELDS if merged[n]["found"]]
    if found:
        conn.execute(
            "update tasks set status = 'cancelled' where deal_id = %s and status = 'open' and missing_field = any(%s)",
            (deal_id, found))
    return merged
