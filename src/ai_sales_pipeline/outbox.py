"""The outbox: email that waits for a person. Used by invoices and welcome emails.

A message is created pending. A person (optionally after editing the text) approves it; only then ``send_approved``
hands it to the P4 SMTP sender. The database refuses a send without an approver on record, a change to the text after
approval, and an invoice email unless its invoice is approved (migration 0008), so nothing here can be skipped by a
direct update either.

Failure follows the follow-ups rule: the attempt and the error are recorded, a task is opened, the message stays
approved and is retried on the next call; it is never marked sent unless the mail server accepted it. Sending is
at-least-once: a crash between the SMTP accept and the database commit would resend that one message.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg

from .followups import FollowupError, tasks
from .followups.mail import MailError, SmtpSender, parse_single_address

COLUMNS = ("id, kind, deal_id, contact_id, invoice_id, to_email, subject, body, status, approved_by, approved_at, message_id, "
           "sent_at, attempts, last_error, run_id, created_by, created_at")


class OutboxError(RuntimeError):
    """A message operation was refused (empty text, bad address, wrong status, ...)."""


def _log(conn: psycopg.Connection, m: dict[str, Any], actor: str, summary: str, **detail: Any) -> None:
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, contact_id, actor, summary, detail) "
        "values (%s, 'message', %s, %s, %s, %s, %s, %s::jsonb)",
        ("email" if detail.get("direction") == "outbound" else "workflow", m["id"], m["deal_id"], m["contact_id"], actor, summary,
         json.dumps({"message_id_row": str(m["id"]), "kind": m["kind"], **detail}, default=str)))


def get(conn: psycopg.Connection, message_id: Any) -> dict[str, Any]:
    cur = conn.execute(f"select {COLUMNS} from outbound_messages where id = %s", (message_id,))
    row = cur.fetchone()
    if row is None:
        raise OutboxError(f"message {message_id} not found")
    return dict(zip([d.name for d in cur.description], row))


def list_messages(conn: psycopg.Connection, status: str | None = "pending") -> list[dict[str, Any]]:
    cur = conn.execute(f"select {COLUMNS} from outbound_messages where (%s::text is null or status = %s) order by created_at, id",
                       (status, status))
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def queue_message(conn: psycopg.Connection, *, kind: str, to: str, subject: str, body: str, actor: str, deal_id: Any = None,
                  contact_id: Any = None, invoice_id: Any = None, run_id: Any = None) -> Any:
    """Create a pending message. The address must be one bare address and the subject one line."""
    try:
        to = parse_single_address(to)
    except FollowupError as exc:
        raise OutboxError(str(exc)) from exc
    if "\n" in subject or "\r" in subject or not subject.strip() or not body.strip():
        raise OutboxError("the subject must be one non-empty line and the body must not be empty")
    with conn.transaction():
        mid = conn.execute(
            "insert into outbound_messages (kind, deal_id, contact_id, invoice_id, to_email, subject, body, run_id, created_by) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
            (kind, deal_id, contact_id, invoice_id, to, subject.strip(), body, run_id, actor)).fetchone()[0]
        _log(conn, {"id": mid, "deal_id": deal_id, "contact_id": contact_id, "kind": kind}, actor,
             f"Message drafted ({kind}): {subject.strip()}", status="pending")
    return mid


def edit_message(conn: psycopg.Connection, message_id: Any, subject: str, body: str, editor: str) -> None:
    if not editor.strip():
        raise OutboxError("an editor needs a name")
    if "\n" in subject or "\r" in subject or not subject.strip() or not body.strip():
        raise OutboxError("the subject must be one non-empty line and the body must not be empty")
    m = get(conn, message_id)
    if m["status"] != "pending":
        raise OutboxError(f"only a pending message can be edited; this one is {m['status']}")
    with conn.transaction():
        conn.execute("update outbound_messages set subject = %s, body = %s where id = %s", (subject.strip(), body, message_id))
        _log(conn, m, editor, "Message edited", status="pending")


def approve_message(conn: psycopg.Connection, message_id: Any, approver: str) -> None:
    if not approver.strip():
        raise OutboxError("an approver needs a name")
    m = get(conn, message_id)
    if m["status"] != "pending":
        raise OutboxError(f"only a pending message can be approved; this one is {m['status']}")
    try:
        with conn.transaction():
            conn.execute("update outbound_messages set status = 'approved', approved_by = %s where id = %s", (approver, message_id))
            _log(conn, m, approver, f"Message approved: {m['subject']}", status="approved")
    except psycopg.errors.CheckViolation as exc:
        raise OutboxError(str(exc).splitlines()[0]) from exc


def cancel_message(conn: psycopg.Connection, message_id: Any, actor: str) -> None:
    m = get(conn, message_id)
    if m["status"] not in ("pending", "approved"):
        raise OutboxError(f"a {m['status']} message cannot be cancelled")
    with conn.transaction():
        conn.execute("update outbound_messages set status = 'cancelled' where id = %s", (message_id,))
        _log(conn, m, actor, f"Message cancelled: {m['subject']}", status="cancelled")


@dataclass(frozen=True)
class SendResult:
    message_id: Any
    outcome: str  # sent | failed | blocked
    detail: str = ""


def _attachments(conn: psycopg.Connection, m: dict[str, Any]) -> list[tuple[str, str, bytes]]:
    if m["kind"] != "invoice":
        return []
    from .billing import queue as invoices  # local import: billing imports nothing from here, but keep the edge one-way
    inv = invoices.get(conn, m["invoice_id"])
    return [(f"{inv['number']}.pdf", "application/pdf", invoices.export_invoice(conn, m["invoice_id"], "pdf"))]


def _send_one(conn: psycopg.Connection, sender: SmtpSender, message_id: Any) -> SendResult | None:
    with conn.transaction():
        row = conn.execute("select id from outbound_messages where id = %s and status = 'approved' for update skip locked",
                           (message_id,)).fetchone()
        if row is None:
            return None
        m = get(conn, message_id)
        try:
            attachments = _attachments(conn, m)
        except Exception as exc:  # noqa: BLE001 - an invoice that is no longer approved blocks the send, it is recorded
            conn.execute("update outbound_messages set last_error = %s where id = %s", (str(exc), message_id))
            return SendResult(message_id, "blocked", str(exc))
        msg_id = f"<{uuid.uuid4().hex}@{sender.domain}>"
        try:
            sender.send(to=m["to_email"], subject=m["subject"], body=m["body"], message_id=msg_id, attachments=attachments)
        except MailError as exc:
            conn.execute("update outbound_messages set attempts = attempts + 1, last_error = %s where id = %s", (str(exc), message_id))
            _log(conn, m, "outbox", f"Send failed: {m['subject']}: {exc}", status="approved", error=str(exc))
            tasks.create_task(conn, title=f"Email to {m['to_email']} failed ({exc}). Fix the mail server; it will be retried.",
                              actor="outbox", deal_id=m["deal_id"], contact_id=m["contact_id"])
            return SendResult(message_id, "failed", str(exc))
        conn.execute("update outbound_messages set status = 'sent', message_id = %s, attempts = attempts + 1, last_error = null where id = %s",
                     (msg_id, message_id))
        _log(conn, m, "outbox", f"Email sent: {m['subject']}", status="sent", direction="outbound", message_id=msg_id, to=m["to_email"])
        if m["kind"] == "invoice":
            from .billing import queue as invoices
            invoices.mark_sent(conn, m["invoice_id"], "outbox")
        return SendResult(message_id, "sent")


def send_approved(conn: psycopg.Connection, sender: SmtpSender) -> list[SendResult]:
    """Send every approved message that has not gone out. Pending messages are never touched."""
    ids = [r[0] for r in conn.execute("select id from outbound_messages where status = 'approved' order by created_at, id").fetchall()]
    out = []
    for i in ids:
        r = _send_one(conn, sender, i)
        if r is not None:
            out.append(r)
    return out
