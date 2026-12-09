"""Upload: read the file, store the document with its status, queue the extraction when there is text."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import psycopg

from ..workflows.engine import emit
from ..workflows.registry import Registry
from .text import read_text

_KINDS = {"rfp_brief", "email", "meeting_note", "other"}


@dataclass(frozen=True)
class IngestResult:
    document_id: Any
    status: str  # ready | unsupported | failed | empty
    detail: str = ""
    run_id: Any = None


def ingest_upload(conn: psycopg.Connection, registry: Registry, *, deal_id: str | None, filename: str, data: bytes,
                  kind: str = "other", title: str | None = None, actor: str = "upload") -> IngestResult:
    """A readable file is stored and an extraction queued. A file we cannot read is stored too, with its status
    (unsupported, failed, empty) and the reason, and nothing is queued; the upload never fails silently."""
    kind = kind if kind in _KINDS else "other"
    res = read_text(filename, data)
    status = {"ok": "ready", "error": "failed"}.get(res.status, res.status)
    org = None
    if deal_id:
        row = conn.execute("select organization_id from deals where id = %s::uuid", (deal_id,)).fetchone()
        if row is None:
            raise LookupError(f"deal {deal_id} not found")
        org = row[0]
    with conn.transaction():
        doc_id = conn.execute(
            "insert into documents (deal_id, organization_id, kind, format, title, filename, content, content_sha256, "
            "status, status_detail) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
            (deal_id, org, kind, res.format or "other", title or filename, filename, res.text,
             hashlib.sha256(data).hexdigest(), status, res.detail or None)).fetchone()[0]
        conn.execute(
            "insert into activities (kind, entity_type, entity_id, deal_id, actor, summary, detail) "
            "values ('workflow', 'document', %s, %s, %s, %s, jsonb_build_object('status', %s::text, 'filename', %s::text))",
            (doc_id, deal_id, actor, f"Document uploaded: {filename} ({status})" + (f": {res.detail}" if res.detail else ""),
             status, filename))
    run_id = None
    if status == "ready":
        ids = emit(conn, registry, "document.uploaded", {"document_id": str(doc_id)}, trigger_key=str(doc_id))
        run_id = ids[0] if ids else None
    return IngestResult(doc_id, status, res.detail, run_id)
