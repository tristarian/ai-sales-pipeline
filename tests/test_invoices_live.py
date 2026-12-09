"""Invoice generation from a won deal, against a real Postgres and a local SMTP catcher: the draft, the figure
trace, the review queue, the database rules, idempotence, failure, and the send gate."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import psycopg
import pytest

from ai_sales_pipeline import outbox
from ai_sales_pipeline.billing import BillingError, NotApproved, queue as iq
from ai_sales_pipeline.billing.lines import add_line_item
from ai_sales_pipeline.billing.mailing import queue_invoice_email
from ai_sales_pipeline.followups.mail import SmtpConfig, SmtpSender
from tests.conftest import connect_as
from tests.mailservers import SmtpCatcher, closed_port
from tests.p5_helpers import drain, registry, runs, sender_for, today, win, world

WF = "invoice_generation"


@pytest.fixture()
def conn(dsn):
    with connect_as(dsn, None) as c:
        c.execute("truncate outbound_messages, onboardings, invoices, invoice_counters, proposal_line_items, tasks, "
                  "proposals, workflow_runs, activities, deals, contacts, organizations cascade")
        yield c


@pytest.fixture()
def smtp():
    c = SmtpCatcher().start()
    yield c
    c.stop()


def draft_for(conn, dsn, **kw):
    w = world(conn, **kw)
    win(conn, w["deal"])
    drain(conn, dsn)
    inv = conn.execute("select id from invoices where deal_id=%s", (w["deal"],)).fetchone()
    return w, (inv[0] if inv else None)


# ------------------------------------------------------------------------ the draft
def test_a_won_deal_gets_a_draft_invoice_whose_every_figure_traces(conn, dsn):
    w, inv = draft_for(conn, dsn)
    i = iq.get(conn, inv)
    assert i["status"] == "draft" and i["deal_id"] == w["deal"] and i["proposal_id"] == w["proposal"]
    assert i["number"] == f"INV-{today().year}-0001"
    assert i["issue_date"] == today() and i["due_date"] == today() + timedelta(days=30)
    assert i["total"] == Decimal("12000.00") and i["currency"] == "USD"
    assert [(ln["description"], ln["quantity"], ln["unit_price"], ln["amount"]) for ln in i["lines"]] == [
        ("Design and build", 1, 9000, 9000), ("Training day", 3, 1000, 3000)]
    assert i["flags"] == [] and iq.open_flags(i["body"]) == 0
    assert "proposal.line.1" in i["sources"] and "deal.value" in i["sources"]
    (run,) = runs(conn, WF)
    assert run[0] == "succeeded" and run[3]["invoice_id"] == str(inv)
    assert [s["name"] for s in run[2]] == ["reads", "ai", "review", "output"] and run[2][1]["status"] == "skipped"
    assert conn.execute("select count(*) from activities where entity_type='invoice' and entity_id=%s", (inv,)).fetchone()[0] == 1


def test_a_stage_change_that_is_not_a_win_drafts_nothing(conn, dsn):
    w = world(conn, stage="lead")
    conn.execute("update deals set stage='qualified' where id=%s", (w["deal"],))
    drain(conn, dsn)
    (run,) = runs(conn, WF)
    assert run[0] == "succeeded" and "not a win" in run[3]["skipped"]
    assert conn.execute("select count(*) from invoices").fetchone()[0] == 0


def test_a_deal_that_left_won_before_the_run_drafts_nothing(conn, dsn):
    w = world(conn)
    win(conn, w["deal"])
    conn.execute("update deals set stage='lost' where id=%s", (w["deal"],))
    drain(conn, dsn)
    first, second = runs(conn, WF)
    assert first[0] == second[0] == "succeeded"
    assert "no longer won" in first[3]["skipped"] and "not a win" in second[3]["skipped"]
    assert conn.execute("select count(*) from invoices").fetchone()[0] == 0


def test_invoice_numbers_run_in_sequence_and_a_rolled_back_number_is_not_burned(conn):
    n = lambda c: c.execute("select next_invoice_number(2027)").fetchone()[0]  # noqa: E731
    assert n(conn) == "INV-2027-0001"
    with pytest.raises(RuntimeError):
        with conn.transaction():
            assert n(conn) == "INV-2027-0002"
            raise RuntimeError("the draft failed after taking a number")
    assert n(conn) == "INV-2027-0002"
    assert conn.execute("select next_invoice_number(2028)").fetchone()[0] == "INV-2028-0001"


# ------------------------------------------------------------------ the off states
def test_a_deal_reaching_won_twice_does_not_double_invoice(conn, dsn):
    w = world(conn)
    win(conn, w["deal"])
    drain(conn, dsn)
    conn.execute("update deals set stage='negotiation' where id=%s", (w["deal"],))
    win(conn, w["deal"])
    drain(conn, dsn)
    assert conn.execute("select count(*) from invoices where deal_id=%s", (w["deal"],)).fetchone()[0] == 1
    assert conn.execute("select count(*) from activities where entity_type='invoice'").fetchone()[0] == 1
    skipped = [r for r in runs(conn, WF) if "already invoiced" in (r[3] or {}).get("skipped", "")]
    assert len(skipped) == 1
    # and the database refuses a second live invoice for the deal, whoever asks
    inv = iq.get(conn, conn.execute("select id from invoices").fetchone()[0])
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("insert into invoices (deal_id, organization_id, proposal_id, number, issue_date, due_date, currency, lines, total, body) "
                     "values (%s,%s,%s,'INV-9999-0001',%s,%s,'USD','[]'::jsonb,5,'x')",
                     (w["deal"], w["org"], w["proposal"], today(), today()))
    assert inv["status"] == "draft"


def test_a_rejected_invoice_can_be_drafted_again_but_a_live_one_cannot(conn, dsn):
    w, inv = draft_for(conn, dsn)
    iq.reject(conn, inv, "rev", "wrong lines")
    conn.execute("update deals set stage='negotiation' where id=%s", (w["deal"],))
    win(conn, w["deal"])
    drain(conn, dsn)
    rows = conn.execute("select number, status from invoices order by number").fetchall()
    assert [r[1] for r in rows] == ["rejected", "draft"] and rows[0][0] != rows[1][0]


def test_an_invoice_figure_missing_from_its_sources_is_flagged(conn, dsn):
    lines = (("Design and build", 1, 9000),)  # 9,000 in total; the proposal and the deal both say 12,000
    _, inv = draft_for(conn, dsn, lines=lines)
    i = iq.get(conn, inv)
    assert [(f["kind"], f["detail"]) for f in i["flags"]] == [("unverified", "9,000")]
    assert "[[UNVERIFIED: 9,000]]" in i["body"]
    with pytest.raises(BillingError, match="flag"):
        iq.approve(conn, inv, "rev")
    with pytest.raises(psycopg.errors.CheckViolation):  # the database says the same to a direct update
        conn.execute("update invoices set status='approved', reviewed_by='rev' where id=%s", (inv,))
    assert iq.approve(conn, inv, "rev", acknowledge_flags=True)["status"] == "approved"


def test_a_reviewer_edit_that_adds_a_figure_no_source_has_is_flagged_and_clears_the_acknowledgement(conn, dsn):
    _, inv = draft_for(conn, dsn)
    body = iq.get(conn, inv)["body"]
    edited = iq.edit_draft(conn, inv, body + "\n\nA discount of 777 applies.", "rev")
    assert "[[UNVERIFIED: 777]]" in edited["body"] and edited["flags"][0]["detail"] == "777"
    with pytest.raises(BillingError):
        iq.approve(conn, inv, "rev")


def test_only_an_accepted_proposal_with_line_items_can_be_invoiced_and_a_failure_is_logged(conn, dsn):
    w = world(conn, proposal="draft")  # a draft proposal is not accepted
    win(conn, w["deal"])
    drain(conn, dsn)
    (run,) = runs(conn, WF)
    assert run[0] == "failed" and "approved proposal" in run[1]
    assert run[2][-1]["name"] == "reads" and run[2][-1]["status"] == "failed" and run[2][-1]["error"]
    assert conn.execute("select stage from deals where id=%s", (w["deal"],)).fetchone()[0] == "won"  # the stage change stands
    assert conn.execute("select count(*) from invoices").fetchone()[0] == 0


def test_a_failure_while_writing_rolls_the_draft_back_and_the_stage_change_stands(conn, dsn, monkeypatch):
    import importlib
    mod = importlib.import_module("ai_sales_pipeline.workflows.invoice_generation")  # the package attribute is the Workflow

    def boom(*a, **k):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(mod, "build_invoice", boom)
    w = world(conn)
    win(conn, w["deal"])
    drain(conn, dsn)
    (run,) = runs(conn, WF)
    assert run[0] == "failed" and "renderer exploded" in run[1] and run[2][-1]["name"] == "output"
    assert conn.execute("select stage from deals where id=%s", (w["deal"],)).fetchone()[0] == "won"
    assert conn.execute("select count(*) from invoices").fetchone()[0] == 0
    assert conn.execute("select next_invoice_number(%s)", (today().year,)).fetchone()[0].endswith("-0001")  # no number burned
    monkeypatch.undo()
    from ai_sales_pipeline.workflows.engine import requeue
    from ai_sales_pipeline.workflows.runner import Runner
    from ai_sales_pipeline.model import StubModel
    requeue(conn, conn.execute("select id from workflow_runs where workflow=%s", (WF,)).fetchone()[0])
    Runner(dsn, registry(), StubModel([])).run_until_empty()
    assert conn.execute("select count(*) from invoices").fetchone()[0] == 1


def test_proposal_line_items_are_frozen_once_the_proposal_leaves_draft(conn):
    w = world(conn)  # proposal is sent
    with pytest.raises(psycopg.errors.CheckViolation):
        add_line_item(conn, w["proposal"], "Late extra", 1, 10)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update proposal_line_items set unit_price = 1 where proposal_id=%s", (w["proposal"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("delete from proposal_line_items where proposal_id=%s", (w["proposal"],))


# ------------------------------------------------------------ approval, PDF, send
def test_no_pdf_and_no_send_before_approval(conn, dsn, smtp):
    w, inv = draft_for(conn, dsn)
    with pytest.raises(NotApproved):
        iq.export_invoice(conn, inv, "pdf")
    with pytest.raises(NotApproved):
        queue_invoice_email(conn, inv, "rev")
    with pytest.raises(psycopg.errors.CheckViolation):  # nor can SQL queue the mail for an unapproved invoice
        conn.execute("insert into outbound_messages (kind, deal_id, invoice_id, to_email, subject, body) "
                     "values ('invoice',%s,%s,'bo@example.com','s','b')", (w["deal"], inv))
    assert outbound(conn) == 0 and smtp.messages == []
    iq.approve(conn, inv, "rev")
    pdf = iq.export_invoice(conn, inv, "pdf")
    assert pdf.startswith(b"%PDF")


def test_the_database_refuses_a_skipped_review_step(conn, dsn):
    _, inv = draft_for(conn, dsn)
    for sql in ("update invoices set status='approved' where id=%s",                      # no reviewer
                "update invoices set status='sent', reviewed_by='rev' where id=%s"):      # draft -> sent
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(sql, (inv,))
    iq.approve(conn, inv, "rev")
    with pytest.raises(psycopg.errors.CheckViolation):  # approved content is frozen
        conn.execute("update invoices set total = 1 where id=%s", (inv,))
    with pytest.raises(psycopg.errors.CheckViolation):  # approved -> draft
        conn.execute("update invoices set status='draft' where id=%s", (inv,))


def outbound(conn) -> int:
    return conn.execute("select count(*) from outbound_messages where kind = 'invoice'").fetchone()[0]


def test_an_approved_invoice_is_sent_with_its_pdf_only_after_the_message_is_approved_too(conn, dsn, smtp):
    w, inv = draft_for(conn, dsn)
    iq.approve(conn, inv, "rev")
    mid = queue_invoice_email(conn, inv, "rev")
    m = outbox.get(conn, mid)
    assert m["status"] == "pending" and m["to_email"] == "bo@example.com" and m["kind"] == "invoice"
    assert outbox.send_approved(conn, sender_for(smtp)) == [] and smtp.messages == []   # not approved: nothing goes
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update outbound_messages set status='sent', message_id='<x@example.com>' where id=%s", (mid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update outbound_messages set status='approved' where id=%s", (mid,))   # an approval needs a name
    outbox.approve_message(conn, mid, "rev")
    (res,) = outbox.send_approved(conn, sender_for(smtp))
    assert res.outcome == "sent"
    (sent,) = smtp.messages
    assert sent["to"] == ["bo@example.com"]
    assert any(part.get_content_type() == "application/pdf" for part in sent["msg"].walk())
    assert iq.get(conn, inv)["status"] == "sent" and iq.get(conn, inv)["sent_at"] is not None
    assert outbox.send_approved(conn, sender_for(smtp)) == [] and len(smtp.messages) == 1   # sent once
    with pytest.raises(BillingError):  # a second email for the same invoice is refused
        queue_invoice_email(conn, inv, "rev")


def test_a_mail_server_that_is_down_leaves_the_message_approved_and_opens_a_task(conn, dsn):
    _, inv = draft_for(conn, dsn)
    iq.approve(conn, inv, "rev")
    mid = queue_invoice_email(conn, inv, "rev")
    outbox.approve_message(conn, mid, "rev")
    dead = SmtpSender(SmtpConfig(host="127.0.0.1", port=closed_port(), starttls=False, sender="billing@example.com", timeout=2))
    (res,) = outbox.send_approved(conn, dead)
    assert res.outcome == "failed"
    m = outbox.get(conn, mid)
    assert m["status"] == "approved" and m["attempts"] == 1 and m["last_error"]
    assert iq.get(conn, inv)["status"] == "approved"
    assert conn.execute("select count(*) from tasks where title like '%%failed%%'").fetchone()[0] == 1


def test_an_invoice_for_a_contact_with_no_email_cannot_be_queued(conn, dsn):
    _, inv = draft_for(conn, dsn, email=None)
    iq.approve(conn, inv, "rev")
    with pytest.raises(BillingError, match="email"):
        queue_invoice_email(conn, inv, "rev")


def test_the_default_registry_carries_both_workflows_on_the_stage_change_event():
    from ai_sales_pipeline.workflows import default_registry
    r = default_registry()
    assert r.get("invoice_generation").trigger.event == "deal.stage_changed"
    assert r.get("client_onboarding").trigger.event == "deal.stage_changed"
