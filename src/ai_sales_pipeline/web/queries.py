"""Reads for the screens. Writes go through the existing Python APIs (review queue, sequences, the stage trigger)."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from ..documents import FIELDS
from .db import one, rows

STAGES = ("lead", "qualified", "proposal", "negotiation", "won", "lost")
STAGE_LABEL = {"lead": "New", "qualified": "Qualified", "proposal": "Proposal", "negotiation": "Negotiation",
               "won": "Won", "lost": "Lost"}
FIELD_LABEL = {"scope": "Scope", "deliverables": "Deliverables", "budget": "Budget", "dates": "Dates",
               "decision_makers": "Decision makers", "constraints": "Constraints"}


def stage_label(stage: str) -> str:
    return STAGE_LABEL.get(stage, stage.replace("_", " ").capitalize())


def money(value: Any, currency: str = "USD") -> str:
    v = Decimal(value or 0)
    text = f"{v:,.0f}" if v == v.to_integral_value() else f"{v:,.2f}"
    return f"${text}" if currency == "USD" else f"{currency} {text}"


def when(ts: datetime | None, today: date) -> str:
    """'Today, 09:42' for today, 'Dec 5, 16:10' for any other day."""
    if ts is None:
        return ""
    hhmm = ts.strftime("%H:%M")
    if ts.date() == today:
        return f"Today, {hhmm}"
    return f"{ts.strftime('%b')} {ts.day}, {hhmm}"


def short_date(ts: datetime | date | None, today: date | None = None) -> str:
    if ts is None:
        return ""
    d = ts.date() if isinstance(ts, datetime) else ts
    if today is not None and d == today:
        return "Today"
    return f"{d.strftime('%b')} {d.day}"


# --------------------------------------------------------------------- board
def board(conn: psycopg.Connection) -> list[dict[str, Any]]:
    cards = rows(conn.execute(
        "select d.id, o.name as org, d.title, d.value, d.currency, d.stage, d.owner, "
        "  greatest(0, floor(extract(epoch from (now() - coalesce((select max(a.occurred_at) from activities a "
        "     where a.deal_id = d.id and a.kind = 'stage_change'), d.created_at))) / 86400))::int as days, "
        "  exists (select 1 from tasks t where t.deal_id = d.id and t.status = 'open' and t.missing_field is not null) as open_questions "
        "from deals d join organizations o on o.id = d.organization_id order by d.updated_at desc, d.id"))
    cols = []
    for stage in STAGES:
        mine = [c for c in cards if c["stage"] == stage]
        total = sum((Decimal(c["value"]) for c in mine), Decimal(0))
        cols.append({"stage": stage, "label": stage_label(stage), "cards": mine, "count": len(mine),
                     "total": money(total, mine[0]["currency"] if mine else "USD")})
    return cols


# --------------------------------------------------------------------- deals
def deal_list(conn: psycopg.Connection, q: str = "") -> list[dict[str, Any]]:
    q = q.strip()
    like = f"%{q}%"
    return rows(conn.execute(
        "select d.id, o.name as org, d.title, d.stage, d.value, d.currency, d.owner from deals d "
        "join organizations o on o.id = d.organization_id "
        "where %s = '' or o.name ilike %s or d.title ilike %s "
        "   or exists (select 1 from contacts c where c.organization_id = o.id and c.full_name ilike %s) "
        "   or exists (select 1 from documents x where x.deal_id = d.id and (x.title ilike %s or x.filename ilike %s)) "
        "order by d.updated_at desc, d.id", (q, like, like, like, like, like)))


def deal(conn: psycopg.Connection, deal_id: Any) -> dict[str, Any] | None:
    return one(conn.execute(
        "select d.id, o.name as org, d.title, d.stage, d.value, d.currency, d.owner from deals d "
        "join organizations o on o.id = d.organization_id where d.id = %s", (deal_id,)))


def timeline_item(a: dict[str, Any]) -> dict[str, Any]:
    """Icon, title and text of one activity row, as the deal page shows it."""
    kind, detail = a["kind"], a["detail"] or {}
    if kind == "stage_change":
        text = f"Moved from {stage_label(str(detail.get('from', '')))} to {stage_label(str(detail.get('to', '')))}" + (
            f" by {a['actor']}." if a["actor"] else ".")
        return {"icon": "arrow-right-circle", "title": "Stage change", "text": text}
    if kind == "email":
        d = detail.get("direction")
        return {"icon": "mail", "title": "Email sent" if d == "outbound" else "Email received" if d == "inbound" else "Email", "text": a["summary"]}
    if kind == "workflow" and a["entity_type"] == "document":
        return {"icon": "file-up", "title": "Document uploaded", "text": a["summary"]}
    icon, title = {"call": ("phone", "Call"), "note": ("sticky-note", "Note"), "meeting": ("calendar", "Meeting"),
                   "record_change": ("pencil", "Record change"), "workflow": ("zap", "Workflow")}.get(kind, ("circle", kind.capitalize()))
    return {"icon": icon, "title": title, "text": a["summary"]}


def activities(conn: psycopg.Connection, deal_id: Any, limit: int = 40) -> list[dict[str, Any]]:
    got = rows(conn.execute(
        "select id, kind, entity_type, actor, summary, detail, occurred_at from activities where deal_id = %s "
        "order by occurred_at desc, id desc limit %s", (deal_id, limit)))
    for a in got:
        a.update(timeline_item(a))
    return got


def facts(conn: psycopg.Connection, deal_id: Any) -> list[dict[str, Any]]:
    got = {r["field"]: r for r in rows(conn.execute(
        "select f.field, f.found, f.value, f.citations, f.source_document_id, d.title as doc_title, d.filename "
        "from deal_facts f left join documents d on d.id = f.source_document_id where f.deal_id = %s", (deal_id,)))}
    out = []
    for name in FIELDS:
        r = got.get(name)
        if r is None:
            continue
        out.append({"field": name, "label": FIELD_LABEL[name], "found": r["found"], "text": fact_text(name, r["value"]) if r["found"] else "",
                    "citations": r["citations"] or [], "doc": r["filename"] or r["doc_title"] or "document"})
    return out


def _long_date(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return str(iso)
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def fact_text(field: str, value: Any) -> str:
    """The stored value of an extracted field as one line of text."""
    if value is None:
        return ""
    if field == "budget" and isinstance(value, dict):
        cur = str(value.get("currency", "USD"))
        return money(value.get("amount", 0), cur)
    if field == "dates" and isinstance(value, dict):
        parts = []
        if value.get("kickoff"):
            parts.append(f"Kickoff {_long_date(value['kickoff'])}")
        if value.get("deadline"):
            parts.append(f"deadline {_long_date(value['deadline'])}")
        return ", ".join(parts)
    if field == "decision_makers" and isinstance(value, list):
        return ", ".join(f"{p['name']} ({p['title']})" if isinstance(p, dict) and p.get("title") else str(p.get("name", p) if isinstance(p, dict) else p)
                         for p in value)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    return str(value)


def open_questions(conn: psycopg.Connection, deal_id: Any) -> list[str]:
    return [r["title"] for r in rows(conn.execute(
        "select title from tasks where deal_id = %s and status = 'open' and missing_field is not null order by created_at, id",
        (deal_id,)))]


def documents(conn: psycopg.Connection, deal_id: Any) -> list[dict[str, Any]]:
    return rows(conn.execute(
        "select id, kind, format, title, filename, uploaded_at from documents where deal_id = %s order by created_at, id", (deal_id,)))


DOC_KIND = {"rfp_brief": "RFP brief", "email": "Email", "meeting_note": "Meeting note", "other": "Document"}


# ----------------------------------------------------------------- proposals
def proposal_rows(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return rows(conn.execute(
        "select p.id, o.name as org, p.title, p.status, p.template, p.body, p.created_at, p.flags_acknowledged, p.reviewed_by, p.reviewed_at, "
        "p.review_note, d.title as deal_title from proposals p join deals d on d.id = p.deal_id "
        "join organizations o on o.id = d.organization_id order by p.created_at desc, p.id"))


def template_label(name: str | None) -> str:
    if not name:
        return ""
    import re

    if re.fullmatch(r"[a-z][a-z0-9_]*", name):
        try:
            from ..proposals.templates import load_template

            return load_template(name).title
        except Exception:  # noqa: BLE001 - a template that cannot be loaded is shown by its name
            return name.replace("_", " ").capitalize()
    return name


# ----------------------------------------------------------------- sequences
def sequence_list(conn: psycopg.Connection) -> list[dict[str, Any]]:
    seqs = rows(conn.execute(
        "select s.id, s.name, s.status, s.stop_reason, s.paused_reason, s.finished_at, c.full_name as contact, c.email, o.name as org "
        "from sequences s left join contacts c on c.id = s.contact_id left join organizations o on o.id = c.organization_id "
        "order by (s.status in ('active', 'paused')) desc, coalesce(s.started_at, s.created_at) desc, s.id"))
    steps = rows(conn.execute(
        "select id, sequence_id, position, day_offset, to_email, subject, status, due_at, sent_at from sequence_steps order by sequence_id, position"))
    by_seq: dict[Any, list[dict[str, Any]]] = {}
    for st in steps:
        by_seq.setdefault(st["sequence_id"], []).append(st)
    for s in seqs:
        mine = by_seq.get(s["id"], [])
        s["steps"] = mine
        s["total"] = len(mine)
        sent = sum(1 for x in mine if x["status"] == "sent")
        s["current"] = min(sent + 1, len(mine)) if mine else 0
        scheduled = [x["due_at"] for x in mine if x["status"] == "approved"]
        s["next_send"] = min(scheduled) if scheduled and s["status"] in ("active", "paused") else None
    return seqs


STEP_PILL = {"sent": ("ok", "Sent"), "pending": ("warn", "Pending approval"), "approved": ("accent", "Scheduled"),
             "cancelled": ("neutral", "Cancelled")}
SEQ_PILL = {"active": ("ok", "Active"), "paused": ("warn", "Paused"), "stopped": ("neutral", "Stopped"),
            "completed": ("neutral", "Completed")}


# --------------------------------------------------------------------- tasks
def open_tasks(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return rows(conn.execute(
        "select t.id, t.title, t.due_date, t.assignee, o.name as org from tasks t left join deals d on d.id = t.deal_id "
        "left join organizations o on o.id = d.organization_id where t.status = 'open' "
        "order by t.due_date nulls last, t.created_at, t.id"))


# --------------------------------------------------------------------- admin
def users(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return rows(conn.execute("select id, full_name, email, role, active from users order by role, full_name"))


def last_runs(conn: psycopg.Connection) -> dict[str, dict[str, Any]]:
    got = rows(conn.execute(
        "select distinct on (workflow) workflow, status, coalesce(finished_at, started_at, queued_at) as at "
        "from workflow_runs order by workflow, coalesce(finished_at, started_at, queued_at) desc, id"))
    return {r["workflow"]: r for r in got}


RUN_PILL = {"succeeded": ("ok", "Succeeded"), "awaiting_review": ("warn", "Awaiting review"), "failed": ("danger", "Failed"),
            "rejected": ("danger", "Rejected"), "queued": ("neutral", "Queued"), "running": ("accent", "Running")}


def spend_this_month(log: Path | None, now: datetime) -> dict[str, Any] | None:
    """Sum of the real spend log for the current month, or None when there is no log to read."""
    if log is None or not log.is_file():
        return None
    prefix = f"{now.year:04d}-{now.month:02d}"
    total = 0.0
    for line in log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if str(row.get("ts", "")).startswith(prefix):
            total += float(row.get("cost_usd", 0.0) or 0.0)
    return {"total": total}


def has_ics_feed(conn: psycopg.Connection) -> bool:
    return bool(conn.execute("select 1 from calendar_events where source like 'ics:%' limit 1").fetchone())


