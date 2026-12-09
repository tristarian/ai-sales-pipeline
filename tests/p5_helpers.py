"""Shared builders for the P5 tests: a won-able deal with an accepted proposal and its line items, a registry that
holds only the two P5 workflows, and a mail catcher sender."""

from __future__ import annotations

from datetime import date

from ai_sales_pipeline.billing.lines import add_line_item
from ai_sales_pipeline.followups.mail import SmtpConfig, SmtpSender
from ai_sales_pipeline.workflows.client_onboarding import client_onboarding
from ai_sales_pipeline.workflows.engine import emit_pending_stage_changes
from ai_sales_pipeline.workflows.invoice_generation import invoice_generation
from ai_sales_pipeline.workflows.registry import Registry
from ai_sales_pipeline.workflows.runner import Runner
from ai_sales_pipeline.model import StubModel

LINES = (("Design and build", 1, 9000), ("Training day", 3, 1000))  # 9,000 + 3 x 1,000 = 12,000


def registry(*workflows) -> Registry:
    r = Registry()
    for w in workflows or (invoice_generation, client_onboarding):
        r.register(w)
    return r


def sender_for(catcher) -> SmtpSender:
    return SmtpSender(SmtpConfig(host="127.0.0.1", port=catcher.port, starttls=False, sender="billing@example.com", timeout=3))


def world(conn, *, stage="negotiation", value=12000, lines=LINES, proposal="sent", total=12000, email="bo@example.com",
          owner="owner-a") -> dict:
    """Organization, contact, deal and (unless ``proposal`` is None) a proposal with line items.
    ``proposal`` is the status it ends in: draft, approved or sent."""
    org = conn.execute("insert into organizations (name, city, country) values (gen_random_uuid()::text || ' Acme Ltd', 'Leeds', 'UK') "
                       "returning id").fetchone()[0]
    contact = conn.execute("insert into contacts (organization_id, full_name, email) values (%s,'Bo Lee',%s) returning id",
                           (org, email)).fetchone()[0]
    deal = conn.execute("insert into deals (organization_id, primary_contact_id, title, stage, value, currency, owner) "
                        "values (%s,%s,'Portal for Acme',%s,%s,'USD',%s) returning id",
                        (org, contact, stage, value, owner)).fetchone()[0]
    out = {"org": org, "contact": contact, "deal": deal, "proposal": None}
    if proposal:
        pid = conn.execute("insert into proposals (deal_id, title, body, total_value, created_by) "
                           "values (%s,'Project proposal','Proposal text',%s,'test') returning id", (deal, total)).fetchone()[0]
        for desc, qty, unit in lines:
            add_line_item(conn, pid, desc, qty, unit)
        if proposal in ("approved", "sent"):
            conn.execute("update proposals set status='approved', reviewed_by='rev' where id=%s", (pid,))
        if proposal == "sent":
            conn.execute("update proposals set status='sent' where id=%s", (pid,))
        out["proposal"] = pid
    return out


def win(conn, deal) -> None:
    conn.execute("update deals set stage='won' where id=%s", (deal,))


def drain(conn, dsn, reg=None):
    """Turn pending stage changes into runs and run them with a model that has no answers (neither workflow calls one)."""
    reg = reg or registry()
    emit_pending_stage_changes(conn, reg)
    return Runner(dsn, reg, StubModel([])).run_until_empty()


def runs(conn, workflow):
    return conn.execute("select status, error, steps, output, review from workflow_runs where workflow=%s order by queued_at, id",
                        (workflow,)).fetchall()


def today() -> date:
    return date.today()
