"""The invoice review queue: drafts wait here; a person edits, approves or rejects them; only an approved invoice can
be exported to PDF or sent. The same rules are enforced in the database (migration 0008), so a direct SQL update cannot
skip them. The figure trace is the P3 code (``proposals.generate.recheck``)."""

from __future__ import annotations

from typing import Any

import psycopg

from ..proposals import MARKER
from ..proposals.export import to_pdf
from ..proposals.generate import recheck
from ..workflows.engine import jsonb
from . import BillingError, NotApproved

COLUMNS = ("id, deal_id, organization_id, proposal_id, number, status, issue_date, due_date, currency, lines, total, body, "
           "flags, sources, flags_acknowledged, run_id, created_by, reviewed_by, reviewed_at, review_note, sent_at, created_at")


def get(conn: psycopg.Connection, invoice_id: Any) -> dict[str, Any]:
    cur = conn.execute(f"select {COLUMNS} from invoices where id = %s", (invoice_id,))
    row = cur.fetchone()
    if row is None:
        raise BillingError(f"invoice {invoice_id} not found")
    return dict(zip([d.name for d in cur.description], row))


def list_queue(conn: psycopg.Connection, status: str | None = "draft") -> list[dict[str, Any]]:
    cur = conn.execute(f"select {COLUMNS} from invoices where (%s::text is null or status = %s) order by created_at, id", (status, status))
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def open_flags(body: str) -> int:
    return len(MARKER.findall(body or ""))


def _log(conn: psycopg.Connection, inv: dict[str, Any], actor: str, summary: str) -> None:
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, organization_id, actor, summary, detail) "
        "values ('workflow', 'invoice', %s, %s, %s, %s, %s, jsonb_build_object('status', %s::text, 'number', %s::text))",
        (inv["id"], inv["deal_id"], inv["organization_id"], actor, summary, inv["status"], inv["number"]))


def edit_draft(conn: psycopg.Connection, invoice_id: Any, body: str, editor: str) -> dict[str, Any]:
    """Replace the text of a draft. A figure that no stored source contains is wrapped as a flag, and any earlier
    acknowledgement of flags is cleared."""
    inv = get(conn, invoice_id)
    if inv["status"] != "draft":
        raise BillingError(f"only a draft can be edited; this invoice is {inv['status']}")
    new_body, flags = recheck(body, inv["sources"])
    conn.execute("update invoices set body = %s, flags = %s, flags_acknowledged = false where id = %s",
                 (new_body, jsonb(flags), invoice_id))
    inv = get(conn, invoice_id)
    _log(conn, inv, editor, f"Invoice {inv['number']} draft edited")
    return inv


def approve(conn: psycopg.Connection, invoice_id: Any, reviewer: str, *, acknowledge_flags: bool = False,
            note: str | None = None) -> dict[str, Any]:
    inv = get(conn, invoice_id)
    if inv["status"] != "draft":
        raise BillingError(f"only a draft can be approved; this invoice is {inv['status']}")
    if not reviewer.strip():
        raise BillingError("a review needs a reviewer")
    n = open_flags(inv["body"])
    if n and not acknowledge_flags:
        raise BillingError(f"the draft still has {n} flag(s); edit them out or approve with acknowledge_flags")
    try:
        conn.execute("update invoices set status = 'approved', reviewed_by = %s, review_note = %s, flags_acknowledged = %s where id = %s",
                     (reviewer, note, bool(n), invoice_id))
    except psycopg.errors.CheckViolation as exc:
        raise BillingError(str(exc).splitlines()[0]) from exc
    inv = get(conn, invoice_id)
    _log(conn, inv, reviewer, f"Invoice {inv['number']} approved{' with ' + str(n) + ' acknowledged flag(s)' if n else ''}")
    return inv


def reject(conn: psycopg.Connection, invoice_id: Any, reviewer: str, note: str | None = None) -> dict[str, Any]:
    inv = get(conn, invoice_id)
    if inv["status"] != "draft":
        raise BillingError(f"only a draft can be rejected; this invoice is {inv['status']}")
    try:
        conn.execute("update invoices set status = 'rejected', reviewed_by = %s, review_note = %s where id = %s",
                     (reviewer, note, invoice_id))
    except psycopg.errors.CheckViolation as exc:
        raise BillingError(str(exc).splitlines()[0]) from exc
    inv = get(conn, invoice_id)
    _log(conn, inv, reviewer, f"Invoice {inv['number']} rejected")
    return inv


def require_approved(inv: dict[str, Any]) -> None:
    if inv["status"] not in ("approved", "sent"):
        raise NotApproved(f"invoice {inv['number']} is {inv['status']}: only an approved invoice can be exported or sent")


def export_invoice(conn: psycopg.Connection, invoice_id: Any, fmt: str = "pdf") -> bytes:
    """The PDF of an approved invoice. A draft or rejected invoice is refused: no PDF exists before approval."""
    if fmt != "pdf":
        raise ValueError(f"unknown export format {fmt!r}: use pdf")
    inv = get(conn, invoice_id)
    require_approved(inv)
    return to_pdf(f"Invoice {inv['number']}", inv["body"])


def mark_sent(conn: psycopg.Connection, invoice_id: Any, actor: str) -> dict[str, Any]:
    inv = get(conn, invoice_id)
    require_approved(inv)
    if inv["status"] == "sent":
        return inv
    conn.execute("update invoices set status = 'sent' where id = %s", (invoice_id,))
    inv = get(conn, invoice_id)
    _log(conn, inv, actor, f"Invoice {inv['number']} sent")
    return inv
