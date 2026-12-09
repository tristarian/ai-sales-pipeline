"""Sequences: start, approve, send what is due, stop on a reply or a stage change.

The rules, in the order they bite:
  * every step needs a person's approval before it can be sent (the database refuses a send without it);
  * a step is sent only while its sequence is active and its deal is still in the stage it was started in;
  * when the mail server fails, the send is recorded as failed, the sequence is PAUSED and a task is opened; the step
    stays approved and is retried after a person resumes the sequence. A step is never skipped;
  * a reply from the contact (found by polling the mailbox over IMAP) stops the sequence; an out-of-office is logged
    and ignored;
  * if the mailbox cannot be read, nothing is sent in that tick (a reply might be waiting).

Sending is at-least-once: a crash between the SMTP accept and the database commit would resend that one step.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from ..proposals import ProposalError, review_queue
from ..proposals.export import export_proposal
from . import FollowupError, tasks
from .mail import ImapReplyChecker, InboundMessage, MailError, SmtpSender, parse_single_address
from .templates import DEFAULT_SEQUENCE, render_step

CLOSED_STAGES = ("won", "lost")


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _log(conn: psycopg.Connection, *, kind: str = "workflow", entity_type: str = "sequence", entity_id: Any = None, deal_id: Any = None,
         contact_id: Any = None, actor: str, summary: str, occurred_at: datetime | None = None, **detail: Any) -> None:
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, contact_id, actor, summary, detail, occurred_at) "
        "values (%s,%s,%s,%s,%s,%s,%s,%s::jsonb, coalesce(%s, clock_timestamp()))",
        (kind, entity_type, entity_id, deal_id, contact_id, actor, summary, json.dumps(detail, default=str), occurred_at))


# ------------------------------------------------------------------- start
def start_sequence(conn: psycopg.Connection, *, name: str, contact_id: Any, started_by: str, deal_id: Any = None,
                   steps: list[dict[str, Any]] | None = None, proposal_id: Any = None, now: datetime | None = None) -> Any:
    """Create an active sequence whose steps are rendered from templates (default: day 0, 3, 7). Every step starts
    pending: nothing goes out until someone approves it. ``proposal_id`` attaches that proposal to the first step."""
    now = _now(now)
    contact = conn.execute("select c.full_name, c.email, o.name from contacts c left join organizations o on o.id = c.organization_id "
                           "where c.id = %s", (contact_id,)).fetchone()
    if contact is None:
        raise FollowupError(f"contact {contact_id} not found")
    full_name, email, org_name = contact
    try:
        email = parse_single_address(email)
    except FollowupError as exc:
        raise FollowupError(f"contact {full_name} has no usable email address: {exc}") from exc
    deal = None
    if deal_id:
        deal = conn.execute("select title, stage from deals where id = %s", (deal_id,)).fetchone()
        if deal is None:
            raise FollowupError(f"deal {deal_id} not found")
        if deal[1] in CLOSED_STAGES:
            raise FollowupError(f"deal is {deal[1]} (closed): no follow-up sequence for it")
    if conn.execute("select 1 from sequences where contact_id = %s and status in ('active', 'paused')", (contact_id,)).fetchone():
        raise FollowupError(f"{full_name} is already in a live sequence")
    ctx = {"contact": {"full_name": full_name, "first_name": full_name.split()[0], "email": email},
           "organization": {"name": org_name or ""}, "deal": {"title": deal[0] if deal else name}, "sender": started_by}
    templates = steps or DEFAULT_SEQUENCE
    rendered = [(t["day"], *render_step(t, ctx)) for t in templates]  # refuse a bad template before writing anything
    with conn.transaction():
        sid = conn.execute(
            "insert into sequences (name, deal_id, contact_id, status, stage_at_start, started_by, started_at) "
            "values (%s,%s,%s,'active',%s,%s,%s) returning id", (name, deal_id, contact_id, deal[1] if deal else None, started_by, now)).fetchone()[0]
        for pos, (day, subject, body) in enumerate(rendered, start=1):
            conn.execute(
                "insert into sequence_steps (sequence_id, position, day_offset, to_email, subject, body, proposal_id, due_at) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s)",
                (sid, pos, day, email, subject, body, proposal_id if pos == 1 else None, now + timedelta(days=day)))
    return sid


# ---------------------------------------------------------------- approval
def _check_actor(actor: str, what: str) -> None:
    if not (actor or "").strip():
        raise FollowupError(f"{what} needs a name")


def approve_step(conn: psycopg.Connection, step_id: Any, approver: str) -> None:
    _check_actor(approver, "an approver")
    with conn.transaction():
        row = conn.execute(
            "select st.status, s.status, s.deal_id, s.contact_id, st.position, st.sequence_id from sequence_steps st "
            "join sequences s on s.id = st.sequence_id where st.id = %s for update of st", (step_id,)).fetchone()
        if row is None:
            raise FollowupError(f"step {step_id} not found")
        if row[0] != "pending":
            raise FollowupError(f"only a pending step can be approved; this one is {row[0]}")
        if row[1] not in ("active", "paused"):
            raise FollowupError(f"the sequence is {row[1]}")
        conn.execute("update sequence_steps set status = 'approved', approved_by = %s where id = %s", (approver, step_id))
        _log(conn, entity_id=row[5], deal_id=row[2], contact_id=row[3], actor=approver, summary=f"Step {row[4]} approved",
             step_id=str(step_id))


def approve_sequence(conn: psycopg.Connection, sequence_id: Any, approver: str) -> int:
    """Approve every pending step as written. Returns how many were approved."""
    ids = [r[0] for r in conn.execute("select id from sequence_steps where sequence_id = %s and status = 'pending' order by position",
                                      (sequence_id,)).fetchall()]
    for i in ids:
        approve_step(conn, i, approver)
    return len(ids)


def edit_step(conn: psycopg.Connection, step_id: Any, subject: str, body: str, editor: str) -> None:
    """Change the text of a pending step. Control characters in the subject are refused."""
    _check_actor(editor, "an editor")
    if "\n" in subject or "\r" in subject or not subject.strip() or not body.strip():
        raise FollowupError("the subject must be one non-empty line and the body must not be empty")
    with conn.transaction():
        row = conn.execute("select st.status, s.deal_id, s.contact_id, s.id, st.position from sequence_steps st "
                           "join sequences s on s.id = st.sequence_id where st.id = %s for update of st", (step_id,)).fetchone()
        if row is None:
            raise FollowupError(f"step {step_id} not found")
        if row[0] != "pending":
            raise FollowupError(f"only a pending step can be edited; this one is {row[0]}")
        conn.execute("update sequence_steps set subject = %s, body = %s where id = %s", (subject.strip(), body, step_id))
        _log(conn, entity_id=row[3], deal_id=row[1], contact_id=row[2], actor=editor, summary=f"Step {row[4]} edited")


# --------------------------------------------------------- stop/pause/resume
def _set_status(conn: psycopg.Connection, sequence_id: Any, actor: str, *, to: str, reason: str, frm: tuple[str, ...]) -> None:
    column = "stop_reason" if to == "stopped" else "paused_reason"
    with conn.transaction():
        conn.execute("select set_config('app.actor', %s, true)", (actor,))
        row = conn.execute(f"update sequences set status = %s, {column} = %s where id = %s and status = any(%s) returning id",
                           (to, reason, sequence_id, list(frm))).fetchone()
        if row is None:
            cur = conn.execute("select status from sequences where id = %s", (sequence_id,)).fetchone()
            raise FollowupError(f"sequence {sequence_id} is {cur[0] if cur else 'missing'}: cannot go to {to}")


def stop_sequence(conn: psycopg.Connection, sequence_id: Any, actor: str, reason: str) -> None:
    _check_actor(actor, "stopping a sequence")
    _set_status(conn, sequence_id, actor, to="stopped", reason=reason, frm=("active", "paused"))


def pause_sequence(conn: psycopg.Connection, sequence_id: Any, actor: str, reason: str) -> None:
    _check_actor(actor, "pausing a sequence")
    _set_status(conn, sequence_id, actor, to="paused", reason=reason, frm=("active",))


def resume_sequence(conn: psycopg.Connection, sequence_id: Any, actor: str) -> None:
    """Un-pause. A sequence whose deal has since changed stage is stopped by the database before this runs."""
    _check_actor(actor, "resuming a sequence")
    with conn.transaction():
        conn.execute("select set_config('app.actor', %s, true)", (actor,))
        row = conn.execute("update sequences set status = 'active', paused_reason = null where id = %s and status = 'paused' returning id",
                           (sequence_id,)).fetchone()
        if row is None:
            raise FollowupError(f"sequence {sequence_id} is not paused")


# ------------------------------------------------------------------ sending
@dataclass(frozen=True)
class SendResult:
    step_id: Any
    sequence_id: Any
    outcome: str  # sent | failed | awaiting_approval | blocked | stopped
    detail: str = ""


def _note_block(conn, step_id, sequence_id, deal_id, contact_id, reason: str, summary: str) -> None:
    """Record why a step is held, once per reason (a tick every minute must not fill the log)."""
    changed = conn.execute("update sequence_steps set last_error = %s where id = %s and last_error is distinct from %s returning id",
                           (reason, step_id, reason)).fetchone()
    if changed:
        _log(conn, entity_id=sequence_id, deal_id=deal_id, contact_id=contact_id, actor="followups", summary=summary, step_id=str(step_id))


def _send_one(conn: psycopg.Connection, sender: SmtpSender, step_id: Any, now: datetime) -> SendResult | None:
    with conn.transaction():
        row = conn.execute(
            "select st.id, st.sequence_id, st.position, st.status, st.to_email, st.subject, st.body, st.proposal_id, st.due_at, st.attempts, "
            "s.status, s.deal_id, s.contact_id, s.stage_at_start, s.name "
            "from sequence_steps st join sequences s on s.id = st.sequence_id "
            "where st.id = %s for update of st, s skip locked", (step_id,)).fetchone()
        if row is None:
            return None
        (sid, seq_id, pos, st_status, to, subject, body, proposal_id, due_at, attempts, seq_status, deal_id, contact_id, stage0, name) = row
        if seq_status != "active" or st_status not in ("pending", "approved") or due_at > now:
            return None
        if deal_id:
            stage = conn.execute("select stage from deals where id = %s", (deal_id,)).fetchone()[0]
            if stage != stage0:
                conn.execute("select set_config('app.actor', 'followups', true)")
                conn.execute("update sequences set status = 'stopped', stop_reason = %s where id = %s",
                             (f"deal stage changed from {stage0} to {stage}", seq_id))
                return SendResult(sid, seq_id, "stopped", f"deal moved to {stage}")
        if st_status != "approved":
            _note_block(conn, sid, seq_id, deal_id, contact_id, "awaiting approval",
                        f"Step {pos} of {name} is due but awaiting approval; nothing sent")
            return SendResult(sid, seq_id, "awaiting_approval")
        attachments: list[tuple[str, str, bytes]] = []
        if proposal_id:
            try:
                review_queue.require_approved(review_queue.get(conn, proposal_id))
                attachments.append(("proposal.pdf", "application/pdf", export_proposal(conn, proposal_id, "pdf")))
            except ProposalError as exc:
                _note_block(conn, sid, seq_id, deal_id, contact_id, f"proposal not approved: {exc}",
                            f"Step {pos} of {name} is due but its proposal is not approved; nothing sent")
                return SendResult(sid, seq_id, "blocked", str(exc))
        prev = conn.execute("select message_id from sequence_steps where sequence_id = %s and status = 'sent' order by position desc limit 1",
                            (seq_id,)).fetchone()
        message_id = f"<{uuid.uuid4().hex}@{sender.domain}>"
        try:
            sender.send(to=to, subject=subject, body=body, message_id=message_id, in_reply_to=prev[0] if prev else None,
                        attachments=attachments)
        except MailError as exc:
            conn.execute("select set_config('app.actor', 'followups', true)")
            conn.execute("update sequence_steps set attempts = attempts + 1, last_error = %s where id = %s", (str(exc), sid))
            conn.execute("update sequences set status = 'paused', paused_reason = %s where id = %s", (f"send failed: {exc}", seq_id))
            _log(conn, entity_id=seq_id, deal_id=deal_id, contact_id=contact_id, actor="followups",
                 summary=f"Send failed for step {pos} of {name}; sequence paused: {exc}", step_id=str(sid), error=str(exc))
            tasks.create_task(conn, title=f"Sequence paused: email to {to} failed ({exc}). Fix the mail server, then resume.",
                              actor="followups", deal_id=deal_id, contact_id=contact_id, sequence_id=seq_id)
            return SendResult(sid, seq_id, "failed", str(exc))
        conn.execute("select set_config('app.actor', 'followups', true)")
        conn.execute("update sequence_steps set status = 'sent', message_id = %s, sent_at = %s, attempts = attempts + 1, last_error = null "
                     "where id = %s", (message_id, now, sid))
        _log(conn, kind="email", entity_type="contact", entity_id=contact_id, deal_id=deal_id, contact_id=contact_id, actor="followups",
             summary=f"Email sent: {subject}", occurred_at=now, direction="outbound", message_id=message_id, to=to,
             sequence_id=str(seq_id), step=pos)
        if proposal_id:
            review_queue.mark_sent(conn, proposal_id, "followups")
        if conn.execute("select count(*) from sequence_steps where sequence_id = %s and status in ('pending', 'approved')",
                        (seq_id,)).fetchone()[0] == 0:
            conn.execute("update sequences set status = 'completed' where id = %s", (seq_id,))
        return SendResult(sid, seq_id, "sent")


def send_due(conn: psycopg.Connection, sender: SmtpSender, now: datetime | None = None) -> list[SendResult]:
    """Send the next due step of every active sequence (at most one per sequence per call)."""
    now = _now(now)
    ids = [r[0] for r in conn.execute(
        "select st.id from sequence_steps st join sequences s on s.id = st.sequence_id "
        "where s.status = 'active' and st.status in ('pending', 'approved') and st.due_at <= %s "
        "and st.position = (select min(x.position) from sequence_steps x where x.sequence_id = s.id and x.status in ('pending', 'approved')) "
        "order by st.due_at, st.id", (now,)).fetchall()]
    results = []
    for i in ids:
        r = _send_one(conn, sender, i, now)
        if r is not None:
            results.append(r)
    return results


# ------------------------------------------------------------------ replies
def _record_reply(conn: psycopg.Connection, msg: InboundMessage, now: datetime) -> tuple[bool, bool]:
    """Match one inbound message to one of our sequences. Returns ``(recorded, stopped)``: recorded when it was logged,
    stopped when it was a genuine reply that stopped a sequence."""
    if msg.message_id and conn.execute(
            "select 1 from activities where kind = 'email' and detail ->> 'direction' = 'inbound' and detail ->> 'message_id' = %s",
            (msg.message_id,)).fetchone():
        return False, False  # already recorded
    rows = []
    if msg.thread_ids:
        rows = conn.execute(
            "select distinct s.id, s.deal_id, s.contact_id, s.status, c.full_name from sequence_steps st join sequences s on s.id = st.sequence_id "
            "join contacts c on c.id = s.contact_id where st.message_id = any(%s)", (list(msg.thread_ids),)).fetchall()
    if not rows and msg.from_addr:
        rows = conn.execute(
            "select s.id, s.deal_id, s.contact_id, s.status, c.full_name from sequences s join contacts c on c.id = s.contact_id "
            "where s.status in ('active', 'paused') and lower(c.email) = %s", (msg.from_addr,)).fetchall()
    if not rows:
        return False, False
    stopped = False
    for seq_id, deal_id, contact_id, status, full_name in rows:
        label = "Auto-reply" if msg.automatic else "Reply"
        _log(conn, kind="email", entity_type="contact", entity_id=contact_id, deal_id=deal_id, contact_id=contact_id, actor="followups",
             summary=f"{label} received: {msg.subject}", occurred_at=now, direction="inbound", message_id=msg.message_id or None,
             **{"from": msg.from_addr, "sequence_id": str(seq_id), "automatic": msg.automatic})
        if msg.automatic or status not in ("active", "paused"):
            continue
        stop_sequence(conn, seq_id, "followups", f"reply received from {msg.from_addr}")
        tasks.create_task(conn, title=f"{full_name} replied: read it and respond", actor="followups", deal_id=deal_id,
                          contact_id=contact_id, sequence_id=seq_id)
        stopped = True
    return True, stopped


def poll_replies(conn: psycopg.Connection, checker: ImapReplyChecker, now: datetime | None = None) -> int:
    """Read unseen mail; every message matched to one of our sequences is recorded once and, if it is a real reply,
    stops that sequence. Raises MailError when the mailbox cannot be read."""
    now = _now(now)
    matched: list[InboundMessage] = []
    stopped = 0
    for msg in checker.fetch_unseen():
        with conn.transaction():
            recorded, hit = _record_reply(conn, msg, now)
        stopped += hit
        if recorded:
            matched.append(msg)
    checker.mark_seen(matched)
    return stopped


@dataclass
class TickResult:
    replies_matched: int = 0
    reply_check_error: str | None = None
    sent: int = 0
    results: list[SendResult] = field(default_factory=list)
    reminders: list[dict[str, Any]] = field(default_factory=list)


def tick(conn: psycopg.Connection, sender: SmtpSender, checker: ImapReplyChecker, now: datetime | None = None) -> TickResult:
    """One pass: read replies, send what is due, fire reminders. If the mailbox cannot be read nothing is sent."""
    now = _now(now)
    out = TickResult()
    try:
        out.replies_matched = poll_replies(conn, checker, now)
    except MailError as exc:
        out.reply_check_error = str(exc)
        _log(conn, actor="followups", summary=f"Reply check failed; no follow-ups sent this round: {exc}", error=str(exc))
    else:
        out.results = send_due(conn, sender, now)
        out.sent = sum(1 for r in out.results if r.outcome == "sent")
    out.reminders = tasks.due_reminders(conn, now)
    return out
