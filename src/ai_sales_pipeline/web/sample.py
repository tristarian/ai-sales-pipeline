"""A small, fixed dataset the screens are checked against: fourteen deals across the six stages, one deal with a full
history (activity, cited facts, open questions, documents), six proposals in every status, five sequences, accounts,
workflow runs and a month of spend.

Run it with ``asp-web load-sample``. Dates are relative to today, so "Today" and "Dec 5" read the way the screens show
them on the day it is loaded. Ids derive from names (uuid5), so loading twice does nothing the second time.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from . import auth

NS = uuid.UUID("0b6a1b0e-6d2b-4a53-9d3c-3a5c8f7e1c42")


def uid(name: str) -> uuid.UUID:
    return uuid.uuid5(NS, name)


USERS = [("Maya Chen", "maya.chen@example.com", "admin"), ("Daniel Okafor", "daniel.okafor@example.com", "member"),
         ("Priya Nair", "priya.nair@example.com", "member"), ("Tom Becker", "tom.becker@example.com", "member")]
INITIALS = {"MC": "Maya Chen", "DO": "Daniel Okafor", "PN": "Priya Nair", "TB": "Tom Becker"}

# stage, organization, title, value, owner initials, days in stage, previous stage
DEALS = [
    ("lead", "Brightwater Logistics", "Warehouse analytics dashboard", 24000, "DO", 3, None),
    ("lead", "Harbor & Pine Realty", "Lead routing automation", 18500, "MC", 1, None),
    ("lead", "Northfield Dental Group", "Patient intake workflow", 12000, "PN", 6, None),
    ("qualified", "Alder Health Partners", "Referral tracking portal", 56000, "MC", 9, "lead"),
    ("qualified", "Cedarline Foods", "Supplier onboarding flow", 38000, "TB", 4, "lead"),
    ("qualified", "Summit Peak Outfitters", "Order data cleanup", 21000, "DO", 11, "lead"),
    ("proposal", "Kestrel Energy Services", "Field reporting platform", 72000, "PN", 5, "qualified"),
    ("proposal", "Lumen Education Trust", "Enrolment pipeline rebuild", 48000, "MC", 8, "qualified"),
    ("negotiation", "Meridian Freight Co.", "Dispatch scheduling tool", 96000, "TB", 14, "proposal"),
    ("negotiation", "Oakridge Insurance Brokers", "Quote comparison engine", 64000, "DO", 7, "proposal"),
    ("won", "Tidewater Marine Supply", "Inventory sync", 41000, "PN", 2, "negotiation"),
    ("won", "Foxglove Studios", "Client portal", 27500, "MC", 19, "negotiation"),
    ("won", "Bluebird Credit Union", "Case management", 83000, "TB", 33, "negotiation"),
    ("lost", "Granite Ridge Builders", "Estimating assistant", 35000, "DO", 21, "proposal"),
]

KESTREL_BODY = """## Overview

Kestrel Energy Services needs a field reporting platform for 40 technicians, covering a mobile app, a reporting dashboard and an admin console.

## Investment

Phase one is priced at [[UNVERIFIED: $48,000]] as a fixed fee, invoiced in three milestones.

## Timeline

Work begins on [[MISSING: start date]] with go-live targeted for June 30, 2027, subject to access to the dispatch database.

## Deliverables

Mobile app, reporting dashboard, admin console, and two training sessions for the operations team.

## Terms

Quote valid for 30 days. Payment terms net 14 from each milestone.
"""

# org, template label, days ago created, final status, flags in the body
PROPOSALS = [
    ("Kestrel Energy Services", "Field project, fixed fee", 1, "draft", 2),
    ("Lumen Education Trust", "Platform rebuild", 2, "draft", 1),
    ("Meridian Freight Co.", "Field project, fixed fee", 4, "approved", 0),
    ("Alder Health Partners", "Portal build", 5, "draft", 3),
    ("Oakridge Insurance Brokers", "Platform rebuild", 7, "sent", 0),
    ("Granite Ridge Builders", "Assistant pilot", 12, "rejected", 1),
]

SUBJECTS = ["Introduction and availability", "Follow-up with proposal summary", "Closing check-in"]
# contact, email, organization, started days ago, per-step (status, due offset in days from today), stop reason
SEQUENCES = [
    ("Dana Whitfield", "Kestrel Energy Services", 5, [("sent", -5), ("pending", -2), ("approved", 2)], None),
    ("Helen Marsh", "Lumen Education Trust", 6, [("approved", 1), ("pending", 4), ("pending", 8)], None),
    ("Rob Castellano", "Oakridge Insurance Brokers", 7, [("sent", -9), ("sent", -6), ("approved", 4)], None),
    ("Aisha Rahman", "Alder Health Partners", 8, [("sent", -5), ("approved", 3), ("pending", 7)], None),
    ("Marcus Bell", "Meridian Freight Co.", 20, [("sent", -9), ("pending", -6), ("pending", -2)], "stopped"),
]


def _proposal_body(org: str, flags: int) -> str:
    parts = [f"## Overview\n\nA proposal for {org}.\n"]
    marks = ["[[UNVERIFIED: $48,000]]", "[[MISSING: start date]]", "[[UNVERIFIED: 30 days]]"][:flags]
    parts.append("## Terms\n\n" + (" ".join(f"Open point {m}." for m in marks) if marks else "Quote valid for the period agreed.") + "\n")
    return "\n".join(parts)


def load_sample(dsn: str, *, now: datetime | None = None, spend_log: Path | str | None = None,
                password: str | None = None) -> dict[str, int]:
    """Load the dataset; returns counts, or {} when it is already there."""
    tz = ZoneInfo(os.environ.get("ASP_TIMEZONE", "UTC") or "UTC")  # the zone the screens show times in
    now = (now or datetime.now(UTC)).astimezone(tz)
    day0 = datetime.combine(now.date(), time(0, 0), tzinfo=tz)

    def at(days_ago: int, hh: int, mm: int) -> datetime:
        return day0 - timedelta(days=days_ago) + timedelta(hours=hh, minutes=mm)

    password = password if password is not None else os.environ.get("ASP_SAMPLE_PASSWORD", "")
    counts: dict[str, int] = {}
    with psycopg.connect(dsn) as conn:
        conn.execute("set role admin")
        conn.execute("select set_config('app.actor', 'sample-loader', false)")
        if conn.execute("select 1 from organizations where id = %s", (uid("org:Kestrel Energy Services"),)).fetchone():
            return {}
        org_ids: dict[str, uuid.UUID] = {}
        deal_ids: dict[str, uuid.UUID] = {}
        for i, (stage, org, title, value, who, days, prev) in enumerate(DEALS):
            org_ids[org] = uid(f"org:{org}")
            conn.execute("insert into organizations (id, name) values (%s,%s)", (org_ids[org], org))
            deal_ids[org] = uid(f"deal:{org}")
            created = now - timedelta(days=days + 40)
            updated = now - timedelta(minutes=10 * i)  # listing order: the first deal of a stage was touched last
            conn.execute(
                "insert into deals (id, organization_id, title, stage, value, owner, created_at, updated_at) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                (deal_ids[org], org_ids[org], title, stage, value, INITIALS[who], created if prev else now - timedelta(days=days, hours=2), updated))
            if prev and org != "Kestrel Energy Services":
                conn.execute(
                    "insert into activities (kind, entity_type, entity_id, deal_id, organization_id, actor, summary, detail, occurred_at) "
                    "values ('stage_change','deal',%s,%s,%s,%s,%s,%s,%s)",
                    (deal_ids[org], deal_ids[org], org_ids[org], INITIALS[who], f"Stage changed from {prev} to {stage}",
                     Jsonb({"op": "update", "from": prev, "to": stage}), now - timedelta(days=days, hours=2)))
        counts["deals"] = len(DEALS)

        # ---- people and the Kestrel history
        contacts: dict[str, uuid.UUID] = {}
        for name, org in (("Dana Whitfield", "Kestrel Energy Services"), ("Rob Alvarez", "Kestrel Energy Services"),
                          ("Helen Marsh", "Lumen Education Trust"), ("Rob Castellano", "Oakridge Insurance Brokers"),
                          ("Aisha Rahman", "Alder Health Partners"), ("Marcus Bell", "Meridian Freight Co.")):
            contacts[name] = uid(f"contact:{name}")
            email = name.lower().replace(" ", ".") + "@example.com"
            conn.execute("insert into contacts (id, organization_id, full_name, email) values (%s,%s,%s,%s)",
                         (contacts[name], org_ids[org], name, email))
        k = deal_ids["Kestrel Energy Services"]
        ko = org_ids["Kestrel Energy Services"]
        docs = [("rfp_brief", "pdf", "RFP brief v2", "rfp-brief-v2.pdf", at(3, 16, 10)),
                ("meeting_note", "docx", "Kickoff notes", "Kickoff notes.docx", at(5, 14, 40)),
                ("email", "txt", "Reply from Dana Whitfield", "Reply from Dana Whitfield.txt", at(0, 9, 42))]
        doc_ids = []
        for n, (kind, fmt, title, filename, when) in enumerate(docs):
            did = uid(f"doc:{filename}")
            doc_ids.append(did)
            conn.execute("insert into documents (id, deal_id, organization_id, kind, format, title, filename, content, uploaded_at, created_at) "
                         "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (did, k, ko, kind, fmt, title, filename, f"{title}\n", when, day0 - timedelta(days=7 - n)))
        rfp = doc_ids[0]
        facts = {
            "scope": ("Field reporting platform for 40 technicians, mobile and web", 1, 6, "Field reporting platform for 40 technicians, mobile and web."),
            "deliverables": (["Mobile app", "reporting dashboard", "admin console", "training"], 2, 9, "Deliverables: mobile app, reporting dashboard, admin console, training."),
            "budget": ({"amount": 48000, "currency": "USD"}, 2, 14, "Phase one budget: $48,000 to $60,000, inclusive of training."),
            "dates": ({"kickoff": "2027-02-01", "deadline": "2027-06-30"}, 3, 4, "Kickoff February 2027; go-live by June 30, 2027."),
            "decision_makers": ([{"name": "Dana Whitfield", "title": "COO"}, {"name": "Rob Alvarez", "title": "IT lead"}], 3, 21,
                                "Decision makers: Dana Whitfield (COO), Rob Alvarez (IT lead)."),
            "constraints": (["Must integrate with existing dispatch database"], 4, 2, "Must integrate with existing dispatch database."),
        }
        for field, (value, page, line, text) in facts.items():
            conn.execute("insert into deal_facts (deal_id, field, found, value, source_document_id, citations) values (%s,%s,true,%s,%s,%s)",
                         (k, field, Jsonb(value), rfp, Jsonb([{"line": line, "page": page, "text": text}])))
        questions = [("dates.kickoff", "What is the target start date for the pilot group?"),
                     ("decision_makers", "Who signs the contract on the client side?"),
                     ("constraints", "Is hosting expected to be client-managed or included?")]
        for n, (field, title) in enumerate(questions):
            conn.execute("insert into tasks (deal_id, title, assignee, missing_field, created_at) values (%s,%s,%s,%s,%s)",
                         (k, title, "Priya Nair", field, day0 - timedelta(days=4, minutes=-n)))
        for org, field, title in (("Alder Health Partners", "budget", "What budget has been set aside for this project?"),
                                  ("Lumen Education Trust", "dates", "When would you like the project to start?")):
            conn.execute("insert into tasks (deal_id, title, assignee, missing_field) values (%s,%s,%s,%s)", (deal_ids[org], title, "Maya Chen", field))
        history = [
            ("email", "contact", "Priya Nair logged a reply from Dana Whitfield: confirms the budget range and asks for a revised timeline.",
             {"direction": "inbound"}, at(0, 9, 42), "Priya Nair"),
            ("workflow", "document", "RFP brief v2 (rfp-brief-v2.pdf) added by Maya Chen. Extraction finished: 5 of 6 fields found.",
             {"filename": "rfp-brief-v2.pdf", "status": "ready"}, at(3, 16, 10), "Maya Chen"),
            ("stage_change", "deal", "Stage changed from qualified to proposal", {"op": "update", "from": "qualified", "to": "proposal"}, at(3, 11, 3), "Maya Chen"),
            ("call", "contact", "30 minute discovery call with Dana Whitfield and Rob Alvarez. Scope and reporting needs discussed.", {}, at(5, 14, 0), "Priya Nair"),
            ("note", "deal", "Rob prefers a fixed-fee quote. Board review of vendors happens in January.", {}, at(5, 14, 40), "Priya Nair"),
            ("email", "contact", "Introduction and availability sent to Dana Whitfield.", {"direction": "outbound"}, at(10, 10, 15), "Priya Nair"),
        ]
        for kind, etype, summary, detail, when, actor in history:
            conn.execute(
                "insert into activities (kind, entity_type, entity_id, deal_id, contact_id, organization_id, actor, summary, detail, occurred_at) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (kind, etype, uid(f"act:{summary}"), k, contacts["Dana Whitfield"], ko, actor, summary, Jsonb(detail), when))
        counts["documents"] = len(docs)

        # ---- proposals: always created as drafts, then taken through the real status rules
        for org, template, ago, status, flags in PROPOSALS:
            pid = uid(f"proposal:{org}")
            body = KESTREL_BODY if org == "Kestrel Energy Services" else _proposal_body(org, flags)
            title = next(d[2] for d in DEALS if d[1] == org)
            created = at(ago, 10, 0)
            conn.execute("insert into proposals (id, deal_id, title, body, template, created_by, created_at) values (%s,%s,%s,%s,%s,%s,%s)",
                         (pid, deal_ids[org], f"Proposal: {title}", body, template, "Priya Nair", created))
            if status in ("approved", "sent"):
                conn.execute("update proposals set status = 'approved', reviewed_by = 'Maya Chen' where id = %s", (pid,))
            if status == "sent":
                conn.execute("update proposals set status = 'sent' where id = %s", (pid,))
            if status == "rejected":
                conn.execute("update proposals set status = 'rejected', reviewed_by = 'Maya Chen' where id = %s", (pid,))
        counts["proposals"] = len(PROPOSALS)

        # ---- sequences: started active, steps approved and sent through the real status rules, one stopped by a reply
        for name, org, started, steps, final in SEQUENCES:
            sid = uid(f"sequence:{name}")
            begin = at(started, 9, 0)
            conn.execute("insert into sequences (id, name, deal_id, contact_id, status, stage_at_start, started_by, started_at) "
                         "values (%s,%s,%s,%s,'active',%s,'Priya Nair',%s)",
                         (sid, f"{name} follow-up", deal_ids[org], contacts[name], next(d[0] for d in DEALS if d[1] == org), begin))
            email = name.lower().replace(" ", ".") + "@example.com"
            for pos, ((status, due), day, subject) in enumerate(zip(steps, (0, 3, 7), SUBJECTS), start=1):
                stid = uid(f"step:{name}:{pos}")
                conn.execute("insert into sequence_steps (id, sequence_id, position, day_offset, to_email, subject, body, due_at) "
                             "values (%s,%s,%s,%s,%s,%s,%s,%s)", (stid, sid, pos, day, email, subject, f"{subject}.", at(-due, 9, 0)))
                if status in ("approved", "sent"):
                    conn.execute("update sequence_steps set status = 'approved', approved_by = 'Maya Chen' where id = %s", (stid,))
                if status == "sent":
                    conn.execute("update sequence_steps set status = 'sent', message_id = %s, sent_at = due_at where id = %s",
                                 (f"<{stid}@example.com>", stid))
            if final == "stopped":
                reply = at(6, 11, 0)
                conn.execute("update sequences set status = 'stopped', stop_reason = %s where id = %s",
                             (f"contact replied {reply.day} {reply.strftime('%b')}", sid))
        counts["sequences"] = len(SEQUENCES)

        # ---- workflow runs for the admin screen
        runs = [("proposal_generation", "proposal.requested", "succeeded", at(0, 9, 12)),
                ("invoice_generation", "deal.stage_changed", "awaiting_review", at(3, 15, 40)),
                ("client_onboarding", "deal.stage_changed", "succeeded", at(6, 10, 5)),
                ("deal_stage_followup", "deal.stage_changed", "succeeded", at(0, 8, 0))]
        for wf, event, status, when in runs:
            conn.execute("insert into workflow_runs (workflow, trigger_event, trigger_key, payload, status, queued_at, started_at, finished_at) "
                         "values (%s,%s,%s,'{}'::jsonb,%s,%s,%s,%s)", (wf, event, f"sample:{wf}", status, when, when, when))

        # the triggers wrote their own "created" and "sequence started" rows; the history above is the history
        sample_deals = list(deal_ids.values())
        conn.execute("delete from activities where deal_id = any(%s) and (kind = 'record_change' or entity_type = 'sequence')", (sample_deals,))

        if password:
            for name, email, role in USERS:
                conn.execute("insert into users (id, email, full_name, role, password_hash) values (%s,%s,%s,%s,%s)",
                             (uid(f"user:{email}"), email, name, role, auth.hash_password(password)))
            counts["users"] = len(USERS)
        conn.commit()

    if spend_log:
        path = Path(spend_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y-%m")
        rows: list[dict[str, Any]] = []
        total = 0.0
        for i, cost in enumerate((1.26, 0.97, 0.88, 0.73), start=1):
            total += cost
            rows.append({"ts": f"{stamp}-{min(i * 5, 27):02d}T09:00:00Z", "label": "sample", "model": "anthropic/claude-haiku-5.5",
                         "prompt_tokens": 1000, "completion_tokens": 400, "cost_usd": cost, "cumulative_usd": round(total, 8)})
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        counts["spend_rows"] = len(rows)
    return counts
