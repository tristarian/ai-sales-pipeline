"""Proposals against a real Postgres: the guard in the schema, the workflow, the review queue, export, the off states."""

from __future__ import annotations

import io
import json

import httpx
import psycopg
import pytest

from ai_sales_pipeline.model import OpenRouterModel, StubModel
from ai_sales_pipeline.proposals import ProposalError, review_queue as q
from ai_sales_pipeline.proposals.cli import main as cli_main
from ai_sales_pipeline.proposals.export import export_proposal
from ai_sales_pipeline.workflows import default_registry
from ai_sales_pipeline.workflows.runner import Runner
from tests.conftest import connect_as
from tests.proposal_helpers import answer_json
from ai_sales_pipeline.workflows.engine import jsonb


@pytest.fixture()
def conn(dsn):
    with connect_as(dsn, None) as c:
        c.execute("truncate proposals, deal_facts, tasks, activities, workflow_runs cascade")
        yield c


def _deal(conn, *, facts=True, value=52000, dates=True, title="Portal for Acme"):
    org = conn.execute("insert into organizations (name) values (gen_random_uuid()::text || ' Acme Ltd') returning id").fetchone()[0]
    contact = conn.execute("insert into contacts (organization_id, full_name) values (%s, 'Bo Lee') returning id", (org,)).fetchone()[0]
    deal = conn.execute("insert into deals (organization_id, primary_contact_id, title, value, currency, owner) "
                        "values (%s,%s,%s,%s,'USD','owner-a') returning id", (org, contact, title, value)).fetchone()[0]
    if facts:
        rows = {
            "scope": "a customer portal for order tracking",
            "deliverables": ["Portal web application", "Admin guide", "Training session"],
            "budget": {"amount": 60000, "currency": "USD"},
            "decision_makers": [{"name": "Ada Probe", "title": "Director of Operations"}],
            "constraints": ["Data must stay in the EU"],
        }
        if dates:
            rows["dates"] = {"kickoff": "2027-03-01", "deadline": "2027-06-30"}
        for f in ("scope", "deliverables", "budget", "dates", "decision_makers", "constraints"):
            if f in rows:
                conn.execute("insert into deal_facts (deal_id, field, found, value) values (%s,%s,true,%s)", (deal, f, jsonb(rows[f])))
            else:
                conn.execute("insert into deal_facts (deal_id, field, found) values (%s,%s,false)", (deal, f))
    return deal


def _generate(conn, dsn, deal, model):
    run = q.request_proposal(conn, default_registry(), deal)
    results = Runner(dsn, default_registry(), model).run_until_empty()
    return run, results


def _draft(conn, dsn, **kw):
    deal = _deal(conn, **kw)
    _, results = _generate(conn, dsn, deal, StubModel([answer_json()]))
    assert [r.status for r in results] == ["succeeded"], results
    return q.list_queue(conn)[0]


# ------------------------------------------------------------------------------------- the workflow

def test_a_requested_proposal_becomes_a_draft_built_from_the_verified_fields(conn, dsn):
    deal = _deal(conn)
    model = StubModel([answer_json()])
    run, results = _generate(conn, dsn, deal, model)
    assert [r.status for r in results] == ["succeeded"]
    (p,) = q.list_queue(conn)
    assert p["status"] == "draft" and p["template"] == "standard" and p["deal_id"] == deal and p["run_id"] == run
    assert float(p["total_value"]) == 52000
    assert "Work starts on 2027-03-01" in p["body"] and "[[" not in p["body"] and p["flags"] == []
    assert p["slots"]["investment"]["sources"] == ["deal.value"]
    assert p["sources"]["facts.scope"]["text"] == "a customer portal for order tracking"
    assert "Portal for Acme" in p["title"]
    assert conn.execute("select count(*) from activities where entity_type='proposal' and entity_id=%s", (p["id"],)).fetchone()[0] == 1
    # the prompt shows the facts as data and offers no field that is not a verified source
    assert "Ada Probe" in model.calls[0]["prompt"] and "owner-a" not in model.calls[0]["prompt"]


def test_a_deal_with_no_extracted_facts_gets_a_draft_that_is_all_flags_and_invents_nothing(conn, dsn):
    deal = _deal(conn, facts=False, value=0)
    _, results = _generate(conn, dsn, deal, StubModel(['{"slots": {}}']))
    assert [r.status for r in results] == ["succeeded"]
    (p,) = q.list_queue(conn)
    assert p["body"].count("[[MISSING:") >= 7 and q.open_flags(p["body"]) == len(p["flags"])
    assert "customer portal" not in p["body"] and p["total_value"] is None


def test_a_number_the_model_invented_is_flagged_in_the_stored_draft(conn, dsn):
    deal = _deal(conn)
    bad = json.loads(answer_json())
    bad["slots"]["timeline"]["text"] = "Work starts on 2027-03-01 and runs for 16 weeks."
    _, results = _generate(conn, dsn, deal, StubModel([json.dumps(bad)]))
    (p,) = q.list_queue(conn)
    assert "[[UNVERIFIED: 16]]" in p["body"] and p["flags"] == [{"slot": "timeline", "kind": "unverified", "detail": "16"}]


def test_without_an_api_key_the_run_fails_and_no_draft_exists(conn, dsn, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    deal = _deal(conn)
    run, results = _generate(conn, dsn, deal, OpenRouterModel(api_key=""))
    assert [r.status for r in results] == ["failed"] and "OPENROUTER_API_KEY" in results[0].error
    assert conn.execute("select count(*) from proposals").fetchone()[0] == 0


def test_with_the_model_down_the_run_fails_and_no_draft_exists(conn, dsn):
    def down(request):
        raise httpx.ConnectError("unreachable")

    deal = _deal(conn)
    model = OpenRouterModel(api_key="k", transport=httpx.MockTransport(down))
    _, results = _generate(conn, dsn, deal, model)
    assert [r.status for r in results] == ["failed"] and "model request failed" in results[0].error
    assert conn.execute("select count(*) from proposals").fetchone()[0] == 0


@pytest.mark.parametrize("reply", ["not json at all", '{"slots": []}', "[]"])
def test_a_model_answer_that_is_not_a_slots_object_fails_the_run_and_stores_nothing(conn, dsn, reply):
    deal = _deal(conn)
    _, results = _generate(conn, dsn, deal, StubModel([reply]))
    assert [r.status for r in results] == ["failed"]
    assert conn.execute("select count(*) from proposals").fetchone()[0] == 0


def test_a_deal_that_does_not_exist_fails_the_run(conn, dsn):
    _, results = _generate(conn, dsn, "00000000-0000-0000-0000-000000000001", StubModel([answer_json()]))
    assert [r.status for r in results] == ["failed"] and "not found" in results[0].error


def test_an_unknown_template_fails_the_run(conn, dsn):
    deal = _deal(conn)
    q.request_proposal(conn, default_registry(), deal, template="nope")
    (r,) = Runner(dsn, default_registry(), StubModel([answer_json()])).run_until_empty()
    assert r.status == "failed" and "no template" in r.error


def test_every_request_makes_a_new_draft(conn, dsn):
    deal = _deal(conn)
    q.request_proposal(conn, default_registry(), deal)
    q.request_proposal(conn, default_registry(), deal)
    Runner(dsn, default_registry(), StubModel([answer_json(), answer_json()])).run_until_empty()
    assert len(q.list_queue(conn)) == 2


# ------------------------------------------------------------------------------------- the review queue

def test_a_clean_draft_can_be_approved_and_the_review_is_recorded(conn, dsn):
    p = _draft(conn, dsn)
    done = q.approve(conn, p["id"], "reviewer-a", note="reads well")
    assert done["status"] == "approved" and done["reviewed_by"] == "reviewer-a" and done["reviewed_at"] and done["review_note"] == "reads well"
    assert q.list_queue(conn) == [] and len(q.list_queue(conn, "approved")) == 1


def test_a_draft_with_flags_is_refused_until_the_flags_are_edited_out_or_acknowledged(conn, dsn):
    deal = _deal(conn, dates=False)
    q.request_proposal(conn, default_registry(), deal)
    Runner(dsn, default_registry(), StubModel([answer_json()])).run_until_empty()
    (p,) = q.list_queue(conn)
    assert q.open_flags(p["body"]) >= 1
    with pytest.raises(ProposalError, match="flag"):
        q.approve(conn, p["id"], "reviewer-a")
    assert q.get(conn, p["id"])["status"] == "draft"
    done = q.approve(conn, p["id"], "reviewer-a", acknowledge_flags=True)
    assert done["status"] == "approved" and done["flags_acknowledged"] is True


def test_editing_a_draft_flags_a_new_untraced_figure_and_clears_an_earlier_acknowledgement(conn, dsn):
    p = _draft(conn, dsn)
    edited = q.edit_draft(conn, p["id"], p["body"].replace("52,000 USD", "58,000 USD"), "reviewer-a")
    assert "[[UNVERIFIED: 58,000]]" in edited["body"]
    with pytest.raises(ProposalError):
        q.approve(conn, p["id"], "reviewer-a")
    fixed = q.edit_draft(conn, p["id"], edited["body"].replace("[[UNVERIFIED: 58,000]]", "52,000"), "reviewer-a")
    assert fixed["flags"] == [] and q.approve(conn, p["id"], "reviewer-a")["status"] == "approved"


def test_an_approved_proposal_cannot_be_edited_approved_again_or_rejected(conn, dsn):
    p = _draft(conn, dsn)
    q.approve(conn, p["id"], "reviewer-a")
    with pytest.raises(ProposalError, match="only a draft"):
        q.edit_draft(conn, p["id"], "new text", "reviewer-a")
    with pytest.raises(ProposalError):
        q.approve(conn, p["id"], "reviewer-a")
    with pytest.raises(ProposalError):
        q.reject(conn, p["id"], "reviewer-a")


def test_a_rejected_draft_stays_rejected_and_is_never_exported_or_sent(conn, dsn):
    p = _draft(conn, dsn)
    assert q.reject(conn, p["id"], "reviewer-a", "too vague")["status"] == "rejected"
    with pytest.raises(ProposalError):
        q.approve(conn, p["id"], "reviewer-a")
    for fmt in ("pdf", "docx"):
        with pytest.raises(q.NotApproved):
            export_proposal(conn, p["id"], fmt)
    with pytest.raises(q.NotApproved):
        q.mark_sent(conn, p["id"], "reviewer-a")


def test_an_unapproved_draft_is_refused_for_export_and_for_send(conn, dsn):
    p = _draft(conn, dsn)
    for fmt in ("pdf", "docx"):
        with pytest.raises(q.NotApproved, match="only an approved proposal"):
            export_proposal(conn, p["id"], fmt)
    with pytest.raises(q.NotApproved):
        q.mark_sent(conn, p["id"], "reviewer-a")
    assert q.get(conn, p["id"])["status"] == "draft"


def test_an_approved_proposal_exports_to_pdf_and_docx_and_can_be_marked_sent_once(conn, dsn):
    import docx
    from pypdf import PdfReader

    p = _draft(conn, dsn)
    q.approve(conn, p["id"], "reviewer-a")
    pdf = export_proposal(conn, p["id"], "pdf")
    assert "52,000 USD" in "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(pdf)).pages)
    d = docx.Document(io.BytesIO(export_proposal(conn, p["id"], "docx")))
    assert "customer portal" in "\n".join(x.text for x in d.paragraphs)
    sent = q.mark_sent(conn, p["id"], "reviewer-a")
    assert sent["status"] == "sent" and sent["sent_at"]
    assert q.mark_sent(conn, p["id"], "reviewer-a")["status"] == "sent"
    assert export_proposal(conn, p["id"], "pdf")[:5] == b"%PDF-"
    with pytest.raises(ValueError):
        export_proposal(conn, p["id"], "odt")


def test_an_unknown_proposal_is_refused(conn):
    with pytest.raises(ProposalError, match="not found"):
        q.get(conn, "00000000-0000-0000-0000-000000000001")


def test_a_member_can_review_through_the_queue(conn, dsn):
    p = _draft(conn, dsn)
    with connect_as(dsn, "member") as m:
        assert q.approve(m, p["id"], "member-a")["status"] == "approved"


def test_a_read_only_agent_cannot_change_a_proposal(conn, dsn):
    p = _draft(conn, dsn)
    with connect_as(dsn, "agent_readonly") as a:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            a.execute("update proposals set status = 'approved', reviewed_by = 'x' where id = %s", (p["id"],))
    assert q.get(conn, p["id"])["status"] == "draft"


# ------------------------------------------------------------------------------------- the schema guard

def _sql(conn, sql, *args):
    return conn.execute(sql, args)


def test_the_database_refuses_a_proposal_created_as_anything_but_a_draft(conn):
    deal = _deal(conn, facts=False)
    for status in ("approved", "sent", "rejected", "in_review"):
        with pytest.raises(psycopg.errors.CheckViolation):
            _sql(conn, "insert into proposals (deal_id, title, status, body) values (%s,'x',%s,'text')", deal, status)


def test_the_database_refuses_to_skip_a_review_step(conn, dsn):
    p = _draft(conn, dsn)
    for sql in ("update proposals set status = 'sent' where id = %s",                                   # draft straight to sent
                "update proposals set status = 'approved' where id = %s",                                # no reviewer
                "update proposals set status = 'approved', reviewed_by = '  ' where id = %s"):          # blank reviewer
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(sql, (p["id"],))
    assert q.get(conn, p["id"])["status"] == "draft"


def test_the_database_refuses_approval_of_flagged_text_without_acknowledgement(conn, dsn):
    p = _draft(conn, dsn)
    conn.execute("update proposals set body = body || ' [[UNVERIFIED: 9]]' where id = %s", (p["id"],))
    with pytest.raises(psycopg.errors.CheckViolation, match="flagged"):
        conn.execute("update proposals set status = 'approved', reviewed_by = 'r' where id = %s", (p["id"],))
    conn.execute("update proposals set status = 'approved', reviewed_by = 'r', flags_acknowledged = true where id = %s", (p["id"],))


def test_the_database_clears_an_acknowledgement_when_a_draft_changes_and_freezes_the_text_after_approval(conn, dsn):
    p = _draft(conn, dsn)
    conn.execute("update proposals set flags_acknowledged = true where id = %s", (p["id"],))
    conn.execute("update proposals set body = body || ' more.' where id = %s", (p["id"],))
    assert q.get(conn, p["id"])["flags_acknowledged"] is False
    conn.execute("update proposals set status = 'approved', reviewed_by = 'r' where id = %s", (p["id"],))
    with pytest.raises(psycopg.errors.CheckViolation, match="only a draft"):
        conn.execute("update proposals set body = 'changed' where id = %s", (p["id"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update proposals set status = 'draft' where id = %s", (p["id"],))
    conn.execute("update proposals set status = 'sent' where id = %s", (p["id"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update proposals set status = 'approved' where id = %s", (p["id"],))


# ------------------------------------------------------------------------------------- the command line

def test_the_command_line_requests_lists_approves_and_exports(conn, dsn, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ASP_DATABASE_URL", dsn)
    deal = _deal(conn)
    assert cli_main(["request", "--deal", str(deal)]) == 0
    Runner(dsn, default_registry(), StubModel([answer_json()])).run_until_empty()
    (p,) = q.list_queue(conn)
    capsys.readouterr()
    assert cli_main(["queue"]) == 0 and str(p["id"]) in capsys.readouterr().out
    out = tmp_path / "p.pdf"
    assert cli_main(["export", str(p["id"]), "--format", "pdf", "--out", str(out)]) == 1   # refused: a draft
    assert not out.exists() and "refused" in capsys.readouterr().err
    assert cli_main(["approve", str(p["id"]), "--reviewer", "reviewer-a"]) == 0
    assert cli_main(["export", str(p["id"]), "--format", "pdf", "--out", str(out)]) == 0
    assert out.read_bytes()[:5] == b"%PDF-"
    monkeypatch.delenv("ASP_DATABASE_URL")
    assert cli_main(["queue"]) == 2


# ------------------------------------------------------------------------------------- security review fixes

@pytest.mark.parametrize("set_clause", [
    "status = 'approved', reviewed_by = 'r', body = 'a different body'",
    "status = 'rejected', reviewed_by = 'r', title = 'a different title'",
    "status = 'approved', reviewed_by = 'r', slots = '{}'::jsonb",
    "status = 'approved', reviewed_by = 'r', total_value = 1",
])
def test_one_update_cannot_change_the_content_of_a_non_draft_together_with_its_status(conn, dsn, set_clause):
    p = _draft(conn, dsn)
    conn.execute("update proposals set status = 'approved', reviewed_by = 'r' where id = %s", (p["id"],))
    conn.execute("update proposals set status = 'sent' where id = %s", (p["id"],))   # legal: no content change
    after = q.get(conn, p["id"])
    assert after["status"] == "sent"
    set_clause = set_clause.replace("'approved'", "'sent'").replace("'rejected'", "'sent'")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(f"update proposals set {set_clause} where id = %s", (p["id"],))
    again = q.get(conn, p["id"])
    assert again["body"] == after["body"] and again["title"] == after["title"] and again["total_value"] == after["total_value"]


def test_approved_text_cannot_be_swapped_while_moving_to_sent(conn, dsn):
    p = _draft(conn, dsn)
    q.approve(conn, p["id"], "reviewer-a")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update proposals set status = 'sent', body = 'swapped' where id = %s", (p["id"],))
    assert q.get(conn, p["id"])["body"] == p["body"]


def test_an_update_that_changes_the_body_and_approves_in_one_go_is_checked_against_the_new_body(conn, dsn):
    p = _draft(conn, dsn)
    conn.execute("update proposals set flags_acknowledged = true where id = %s", (p["id"],))
    with pytest.raises(psycopg.errors.CheckViolation, match="flagged"):
        conn.execute("update proposals set status = 'approved', reviewed_by = 'r', flags_acknowledged = true, "
                     "body = body || ' [[UNVERIFIED: 9]]' where id = %s", (p["id"],))
    assert q.get(conn, p["id"])["status"] == "draft"
