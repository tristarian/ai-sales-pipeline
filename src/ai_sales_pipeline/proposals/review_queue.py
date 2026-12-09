"""The review queue: drafts wait here; a person edits, approves or rejects them; only an approved proposal can be
exported or marked sent. The same rules are enforced in the database (migration 0006), so a direct SQL update
cannot skip them.

Every function takes an open connection. The reviewer is a name the caller supplies (accounts arrive with the
screens milestone).
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg

from ..workflows.engine import emit, jsonb
from ..workflows.registry import Registry
from . import MARKER, ProposalError
from .generate import recheck

COLUMNS = ("id, deal_id, title, status, body, total_value, template, slots, flags, sources, run_id, "
           "flags_acknowledged, reviewed_by, reviewed_at, review_note, sent_at, created_at")


class NotApproved(ProposalError):
    """The proposal is not approved: it cannot be exported or sent."""


def request_proposal(conn: psycopg.Connection, registry: Registry, deal_id: Any, template: str = "standard") -> uuid.UUID:
    """Queue the generation of a new draft (every call asks for a new one)."""
    ids = emit(conn, registry, "proposal.requested", {"deal_id": str(deal_id), "template": template},
               trigger_key=f"{deal_id}:{uuid.uuid4()}")
    return ids[0]


def _row(conn: psycopg.Connection, proposal_id: Any) -> dict[str, Any]:
    cur = conn.execute(f"select {COLUMNS} from proposals where id = %s", (proposal_id,))
    row = cur.fetchone()
    if row is None:
        raise ProposalError(f"proposal {proposal_id} not found")
    return dict(zip([d.name for d in cur.description], row))


get = _row


def list_queue(conn: psycopg.Connection, status: str | None = "draft") -> list[dict[str, Any]]:
    cur = conn.execute(
        f"select {COLUMNS} from proposals where (%s::text is null or status = %s) order by created_at, id", (status, status))
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def open_flags(body: str) -> int:
    return len(MARKER.findall(body or ""))


def _log(conn: psycopg.Connection, p: dict[str, Any], actor: str, summary: str) -> None:
    conn.execute(
        "insert into activities (kind, entity_type, entity_id, deal_id, actor, summary, detail) "
        "values ('workflow', 'proposal', %s, %s, %s, %s, jsonb_build_object('status', %s::text))",
        (p["id"], p["deal_id"], actor, summary, p["status"]))


def edit_draft(conn: psycopg.Connection, proposal_id: Any, body: str, editor: str) -> dict[str, Any]:
    """Replace the text of a draft. A figure that no stored source contains is wrapped as a flag, and any earlier
    acknowledgement of flags is cleared."""
    p = _row(conn, proposal_id)
    if p["status"] != "draft":
        raise ProposalError(f"only a draft can be edited; this proposal is {p['status']}")
    new_body, flags = recheck(body, p["sources"])
    conn.execute("update proposals set body = %s, flags = %s, flags_acknowledged = false where id = %s",
                 (new_body, jsonb(flags), proposal_id))
    p = _row(conn, proposal_id)
    _log(conn, p, editor, "Proposal draft edited")
    return p


def approve(conn: psycopg.Connection, proposal_id: Any, reviewer: str, *, acknowledge_flags: bool = False,
            note: str | None = None) -> dict[str, Any]:
    p = _row(conn, proposal_id)
    if p["status"] != "draft":
        raise ProposalError(f"only a draft can be approved; this proposal is {p['status']}")
    if not reviewer.strip():
        raise ProposalError("a review needs a reviewer")
    n = open_flags(p["body"])
    if n and not acknowledge_flags:
        raise ProposalError(f"the draft still has {n} flag(s); edit them out or approve with acknowledge_flags")
    try:
        conn.execute("update proposals set status = 'approved', reviewed_by = %s, review_note = %s, "
                     "flags_acknowledged = %s where id = %s", (reviewer, note, bool(n), proposal_id))
    except psycopg.errors.CheckViolation as exc:
        raise ProposalError(str(exc).splitlines()[0]) from exc
    p = _row(conn, proposal_id)
    _log(conn, p, reviewer, f"Proposal approved{' with ' + str(n) + ' acknowledged flag(s)' if n else ''}")
    return p


def reject(conn: psycopg.Connection, proposal_id: Any, reviewer: str, note: str | None = None) -> dict[str, Any]:
    p = _row(conn, proposal_id)
    if p["status"] != "draft":
        raise ProposalError(f"only a draft can be rejected; this proposal is {p['status']}")
    try:
        conn.execute("update proposals set status = 'rejected', reviewed_by = %s, review_note = %s where id = %s",
                     (reviewer, note, proposal_id))
    except psycopg.errors.CheckViolation as exc:
        raise ProposalError(str(exc).splitlines()[0]) from exc
    p = _row(conn, proposal_id)
    _log(conn, p, reviewer, "Proposal rejected")
    return p


def require_approved(p: dict[str, Any]) -> None:
    if p["status"] not in ("approved", "sent"):
        raise NotApproved(f"proposal {p['id']} is {p['status']}: only an approved proposal can be exported or sent")


def mark_sent(conn: psycopg.Connection, proposal_id: Any, actor: str) -> dict[str, Any]:
    """Record that an approved proposal went out. Sending itself (email) belongs to the follow-ups milestone; this
    is the gate it will call."""
    p = _row(conn, proposal_id)
    require_approved(p)
    if p["status"] == "sent":
        return p
    conn.execute("update proposals set status = 'sent' where id = %s", (proposal_id,))
    p = _row(conn, proposal_id)
    _log(conn, p, actor, "Proposal marked as sent")
    return p
