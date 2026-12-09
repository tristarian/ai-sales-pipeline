"""Client onboarding from a won deal: the checklist (through the P4 tasks module), the welcome email drafted from a
template and sent only after approval, and the off states."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from ai_sales_pipeline import outbox
from ai_sales_pipeline.model import StubModel
from ai_sales_pipeline.onboarding.templates import load_template
from ai_sales_pipeline.workflows.engine import resolve_review
from ai_sales_pipeline.workflows.runner import Runner
from tests.conftest import connect_as
from tests.mailservers import SmtpCatcher
from tests.p5_helpers import drain, registry, runs, sender_for, today, win, world

WF = "client_onboarding"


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


def onboarded(conn, dsn, **kw):
    w = world(conn, **kw)
    win(conn, w["deal"])
    drain(conn, dsn)
    return w


def test_a_won_deal_gets_the_checklist_and_a_pending_welcome_email(conn, dsn, smtp):
    w = onboarded(conn, dsn)
    tpl = load_template("default")
    rows = conn.execute("select title, assignee, due_date, status, source_run_id, created_by from tasks where deal_id=%s order by due_date, title",
                        (w["deal"],)).fetchall()
    assert len(rows) == len(tpl.checklist) and {r[1] for r in rows} == {"owner-a"} and {r[3] for r in rows} == {"open"}
    assert min(r[2] for r in rows) >= today() and max(r[2] for r in rows) <= today() + timedelta(days=60)
    assert all(r[4] is not None and r[5] == "workflow:client_onboarding" for r in rows)
    assert any("Bo Lee" in r[0] for r in rows) and not any("{{" in r[0] for r in rows)
    ob = conn.execute("select template, welcome_message_id, task_ids from onboardings where deal_id=%s", (w["deal"],)).fetchone()
    assert ob[0] == "default" and len(ob[2]) == len(rows)
    m = outbox.get(conn, ob[1])
    assert m["status"] == "pending" and m["kind"] == "welcome" and m["to_email"] == "bo@example.com"
    assert "Bo" in m["body"] and "Portal for Acme" in m["subject"] + m["body"] and "{{" not in m["body"]
    assert smtp.messages == []                                    # drafted, not sent
    (run,) = runs(conn, WF)
    assert run[0] == "succeeded" and [s["name"] for s in run[2]] == ["reads", "ai", "review", "output"]
    assert conn.execute("select count(*) from activities where entity_type='onboarding'").fetchone()[0] == 1


def test_the_welcome_email_goes_out_only_after_a_person_approves_it(conn, dsn, smtp):
    w = onboarded(conn, dsn)
    mid = conn.execute("select welcome_message_id from onboardings").fetchone()[0]
    assert outbox.send_approved(conn, sender_for(smtp)) == [] and smtp.messages == []
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update outbound_messages set status='sent', approved_by='x', message_id='<m@example.com>' where id=%s", (mid,))
    outbox.edit_message(conn, mid, "Welcome aboard", "Hi Bo, welcome. Kickoff details follow.", "owner-a")   # a person may edit first
    outbox.approve_message(conn, mid, "owner-a")
    with pytest.raises(psycopg.errors.CheckViolation):          # the approved text is frozen
        conn.execute("update outbound_messages set body='changed' where id=%s", (mid,))
    (res,) = outbox.send_approved(conn, sender_for(smtp))
    assert res.outcome == "sent"
    (sent,) = smtp.messages
    assert sent["to"] == ["bo@example.com"] and sent["msg"]["Subject"] == "Welcome aboard"
    assert outbox.get(conn, mid)["status"] == "sent"
    assert len(smtp.messages) == 1 and outbox.send_approved(conn, sender_for(smtp)) == []


def test_onboarding_is_not_re_created_on_a_re_trigger(conn, dsn):
    w = onboarded(conn, dsn)
    before = conn.execute("select count(*) from tasks").fetchone()[0]
    conn.execute("update deals set stage='negotiation' where id=%s", (w["deal"],))
    win(conn, w["deal"])
    drain(conn, dsn)
    assert conn.execute("select count(*) from tasks").fetchone()[0] == before
    assert conn.execute("select count(*) from outbound_messages").fetchone()[0] == 1
    assert conn.execute("select count(*) from onboardings").fetchone()[0] == 1
    assert any("already onboarded" in (r[3] or {}).get("skipped", "") for r in runs(conn, WF))
    with pytest.raises(psycopg.errors.UniqueViolation):          # and the database refuses a second one
        conn.execute("insert into onboardings (deal_id, template) values (%s,'default')", (w["deal"],))


def test_a_stage_change_that_is_not_a_win_onboards_nobody(conn, dsn):
    w = world(conn, stage="lead")
    conn.execute("update deals set stage='qualified' where id=%s", (w["deal"],))
    drain(conn, dsn)
    assert conn.execute("select count(*) from onboardings").fetchone()[0] == 0
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0


def test_a_contact_without_an_email_parks_the_run_for_a_person_and_drafts_no_email(conn, dsn):
    w = world(conn, email=None)
    win(conn, w["deal"])
    (res,) = [r for r in drain(conn, dsn) if r.workflow == WF]
    assert res.status == "awaiting_review" and "email" in res.error
    assert conn.execute("select count(*) from onboardings").fetchone()[0] == 0
    assert resolve_review(conn, registry(), res.run_id, approve=True, reviewer="owner-a") == "succeeded"
    assert conn.execute("select welcome_message_id from onboardings").fetchone()[0] is None
    assert conn.execute("select count(*) from outbound_messages").fetchone()[0] == 0
    assert conn.execute("select count(*) from tasks where title like '%%email address%%'").fetchone()[0] == 1


def test_a_failure_while_creating_rolls_everything_back_and_the_stage_change_stands(conn, dsn, monkeypatch):
    from ai_sales_pipeline.onboarding import create as mod
    calls = {"n": 0}
    real = mod.tasks.create_task

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("task store unavailable")
        return real(*a, **k)

    monkeypatch.setattr(mod.tasks, "create_task", flaky)
    w = world(conn)
    win(conn, w["deal"])
    drain(conn, dsn)
    (run,) = runs(conn, WF)
    assert run[0] == "failed" and "task store unavailable" in run[1] and run[2][-1]["name"] == "output"
    assert conn.execute("select stage from deals where id=%s", (w["deal"],)).fetchone()[0] == "won"
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0
    assert conn.execute("select count(*) from onboardings").fetchone()[0] == 0
    assert conn.execute("select count(*) from outbound_messages").fetchone()[0] == 0
