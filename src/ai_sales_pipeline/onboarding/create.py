"""Create a client's onboarding: the checklist as tasks (through the P4 tasks module) and the welcome email as a pending
message in the outbox. Once per deal: the ``onboardings`` row is unique per deal, so a re-trigger finds it and does nothing.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import psycopg

from .. import outbox
from ..followups import FollowupError, tasks
from ..followups.mail import parse_single_address
from ..workflows.engine import jsonb
from . import OnboardingError
from .templates import load_template, render

DEFAULT_TEMPLATE = "default"
ACTOR = "workflow:client_onboarding"


def deal_context(conn: psycopg.Connection, deal_id: Any) -> dict[str, Any]:
    row = conn.execute(
        "select d.title, d.stage, d.owner, o.name, c.id, c.full_name, c.email from deals d "
        "join organizations o on o.id = d.organization_id left join contacts c on c.id = d.primary_contact_id where d.id = %s",
        (deal_id,)).fetchone()
    if row is None:
        raise OnboardingError(f"deal {deal_id} not found")
    title, stage, owner, org, contact_id, name, email = row
    usable = None
    if email:
        try:
            usable = parse_single_address(email)
        except FollowupError:
            usable = None
    return {"stage": stage, "owner": owner, "contact_id": contact_id, "email": usable,
            "ctx": {"contact": {"full_name": name or "the client", "first_name": (name or "there").split()[0], "email": usable or ""},
                    "organization": {"name": org}, "deal": {"title": title}, "sender": owner or "the team"}}


def create_onboarding(conn: psycopg.Connection, deal_id: Any, *, run_id: Any = None, template: str = DEFAULT_TEMPLATE,
                      today: date | None = None) -> dict[str, Any] | None:
    """Create the checklist and the welcome email draft. Returns None when the deal was already onboarded.
    Runs in the caller's transaction: if anything fails, nothing of it is kept."""
    today = today or date.today()
    tpl = load_template(template)
    d = deal_context(conn, deal_id)
    r = render(tpl, d["ctx"])  # refuses a bad template before anything is written
    with conn.transaction():
        conn.execute("select id from deals where id = %s for update", (deal_id,))
        ob = conn.execute("insert into onboardings (deal_id, template, run_id) values (%s,%s,%s) "
                          "on conflict (deal_id) do nothing returning id", (deal_id, tpl.name, run_id)).fetchone()
        if ob is None:
            return None
        task_ids = []
        for item in r.items:
            tid = tasks.create_task(conn, title=item.title, actor=ACTOR, due_date=today + timedelta(days=item.due_days),
                                    deal_id=deal_id, contact_id=d["contact_id"], assignee=d["owner"])
            conn.execute("update tasks set source_run_id = %s where id = %s", (run_id, tid))
            task_ids.append(str(tid))
        message_id = None
        if d["email"]:
            message_id = outbox.queue_message(conn, kind="welcome", to=d["email"], subject=r.subject, body=r.body, actor=ACTOR,
                                              deal_id=deal_id, contact_id=d["contact_id"], run_id=run_id)
        else:
            tid = tasks.create_task(conn, title="Add an email address for the primary contact, then write the welcome email by hand",
                                    actor=ACTOR, due_date=today + timedelta(days=1), deal_id=deal_id,
                                    contact_id=d["contact_id"], assignee=d["owner"])
            conn.execute("update tasks set source_run_id = %s where id = %s", (run_id, tid))
            task_ids.append(str(tid))
        conn.execute("update onboardings set task_ids = %s, welcome_message_id = %s where id = %s",
                     (jsonb(task_ids), message_id, ob[0]))
        conn.execute(
            "insert into activities (kind, entity_type, entity_id, deal_id, actor, summary, detail) "
            "values ('workflow', 'onboarding', %s, %s, %s, %s, %s::jsonb)",
            (ob[0], deal_id, ACTOR, f"Onboarding started: {len(task_ids)} task(s)" + ("; welcome email drafted" if message_id else "; no email address"),
             json.dumps({"run_id": str(run_id), "template": tpl.name, "welcome_message_id": str(message_id) if message_id else None})))
    return {"onboarding_id": str(ob[0]), "tasks": len(task_ids), "welcome_message_id": str(message_id) if message_id else None}
