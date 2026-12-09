"""P3 writes line items when it generates a proposal; they trace to verified sources, stay editable while the proposal
is a draft, and carry through to the invoice. End to end from uploaded documents to a traced invoice."""

from __future__ import annotations

import json

import psycopg
import pytest

from ai_sales_pipeline.billing import BillingError, queue as iq
from ai_sales_pipeline.billing.lines import remove_line_item, update_line_item
from ai_sales_pipeline.documents.ingest import ingest_upload
from ai_sales_pipeline.model import StubModel
from ai_sales_pipeline.proposals import review_queue as q
from ai_sales_pipeline.workflows import default_registry
from ai_sales_pipeline.workflows.runner import Runner
from tests.conftest import connect_as
from tests.p5_helpers import drain, registry, runs, win
from tests.proposal_helpers import answer_json
from tests.test_proposals_live import _deal as proposal_deal


@pytest.fixture()
def conn(dsn):
    with connect_as(dsn, None) as c:
        c.execute("truncate outbound_messages, onboardings, invoices, invoice_counters, proposal_line_items, proposals, "
                  "document_extractions, extracted_fields, documents, deal_facts, tasks, activities, workflow_runs, "
                  "deals, contacts, organizations cascade")
        yield c


def generate(conn, dsn, deal, answers=None):
    q.request_proposal(conn, default_registry(), deal)
    res = Runner(dsn, default_registry(), StubModel(answers or [answer_json()])).run_until_empty()
    assert [r.status for r in res] == ["succeeded"], res
    return q.list_queue(conn, None)[-1]


def lines(conn, pid):
    return conn.execute("select position, description, quantity, unit_price, amount, flag, source_ids from proposal_line_items "
                        "where proposal_id=%s order by position", (pid,)).fetchall()


def test_generating_a_proposal_writes_its_line_items_from_the_deal_value(conn, dsn):
    deal = proposal_deal(conn)
    p = generate(conn, dsn, deal)
    (ln,) = lines(conn, p["id"])
    assert ln[0] == 1 and ln[2] == 1 and ln[3] == 52000 and ln[4] == 52000 and ln[5] is None
    assert "Portal for Acme" in ln[1] and "Training session" in ln[1]
    assert set(ln[6]) == {"deal.title", "facts.deliverables", "deal.value"}
    assert "## Fees" in p["body"] and "52,000 USD" in p["body"]
    assert not [f for f in p["flags"] if f["slot"] == "fees"]


def test_no_deal_value_and_no_budget_fact_flags_the_line_and_the_proposal_body(conn, dsn):
    deal = proposal_deal(conn, value=0)
    conn.execute("update deal_facts set found=false, value=null where deal_id=%s and field='budget'", (deal,))
    p = generate(conn, dsn, deal, [answer_json(drop=("investment",))])
    (ln,) = lines(conn, p["id"])
    assert ln[3] == 0 and ln[5] and "no deal value or budget fact" in ln[5]
    assert "[[MISSING: fee" in p["body"] and [f["kind"] for f in p["flags"] if f["slot"] == "fees"] == ["missing"]
    with pytest.raises(Exception, match="flag"):
        q.approve(conn, p["id"], "rev")


def test_the_budget_fact_is_used_when_the_deal_has_no_value(conn, dsn):
    deal = proposal_deal(conn, value=0)
    p = generate(conn, dsn, deal, [answer_json(drop=("investment",))])
    (ln,) = lines(conn, p["id"])
    assert ln[3] == 60000 and ln[5] is None and "facts.budget" in ln[6]
    assert "60,000 USD" in p["body"]


def test_line_items_stay_editable_while_the_proposal_is_a_draft_and_freeze_after(conn, dsn):
    deal = proposal_deal(conn, value=0)
    conn.execute("update deal_facts set found=false, value=null where deal_id=%s and field='budget'", (deal,))
    p = generate(conn, dsn, deal, [answer_json(drop=("investment",))])
    lid = conn.execute("select id from proposal_line_items where proposal_id=%s", (p["id"],)).fetchone()[0]
    update_line_item(conn, lid, unit_price=45000)
    (ln,) = lines(conn, p["id"])
    assert ln[3] == 45000 and ln[4] == 45000 and ln[5] is None   # a person set the price: the flag is cleared
    remove_line_item(conn, lid)
    assert lines(conn, p["id"]) == []
    q.approve(conn, p["id"], "rev", acknowledge_flags=True)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into proposal_line_items (proposal_id, position, description, quantity, unit_price) "
                     "values (%s,1,'late',1,1)", (p["id"],))


def test_an_unpriced_line_never_makes_an_invoice_for_nothing(conn, dsn):
    deal = proposal_deal(conn, value=0)
    conn.execute("update deal_facts set found=false, value=null where deal_id=%s and field='budget'", (deal,))
    p = generate(conn, dsn, deal, [answer_json(drop=("investment",))])
    q.approve(conn, p["id"], "rev", acknowledge_flags=True)
    win(conn, deal)
    drain(conn, dsn, registry())
    (run,) = runs(conn, "invoice_generation")
    assert run[0] == "rejected" and "nothing to invoice" in run[4]["reason"]
    assert conn.execute("select count(*) from invoices").fetchone()[0] == 0


BRIEF = (
    "Project brief - Acme Ltd\n"
    "Budget: 60k USD\n"
    "Deadline: 30 Jun 2027\n"
    "Sponsor: Ada Probe (Director of Operations)\n"
    "The scope of this engagement is a customer portal for order tracking.\n"
    "Deliverables: Portal web application; Admin guide\n"
)
EXTRACTION = json.dumps({
    "scope": {"value": "a customer portal for order tracking", "lines": [5]},
    "budget": {"amount": 60000, "currency": "USD", "lines": [2]},
    "dates": {"deadline": "2027-06-30", "lines": [3]},
    "decision_makers": {"people": [{"name": "Ada Probe", "title": "Director of Operations"}], "lines": [4]},
    "deliverables": {"values": ["Portal web application", "Admin guide"], "lines": [6]},
    "constraints": None,
})


def test_end_to_end_from_documents_to_a_traced_invoice_with_no_hand_added_lines(conn, dsn):
    org = conn.execute("insert into organizations (name) values (gen_random_uuid()::text || ' Acme Ltd') returning id").fetchone()[0]
    contact = conn.execute("insert into contacts (organization_id, full_name, email) values (%s,'Bo Lee','bo@example.com') returning id", (org,)).fetchone()[0]
    deal = conn.execute("insert into deals (organization_id, primary_contact_id, title, stage, value, currency, owner) "
                        "values (%s,%s,'Portal for Acme','negotiation',52000,'USD','owner-a') returning id", (org, contact)).fetchone()[0]
    up = ingest_upload(conn, default_registry(), deal_id=str(deal), filename="brief.txt", data=BRIEF.encode())
    assert up.status == "ready"
    assert [r.status for r in Runner(dsn, default_registry(), StubModel([EXTRACTION])).run_until_empty()] == ["succeeded"]
    p = generate(conn, dsn, deal, [answer_json(drop=("timeline", "constraints_response"))])
    assert conn.execute("select count(*) from proposal_line_items where proposal_id=%s", (p["id"],)).fetchone()[0] == 1
    q.approve(conn, p["id"], "rev", acknowledge_flags=True)
    win(conn, deal)
    drain(conn, dsn, registry())                      # the only line items in the database are the ones P3 wrote
    (run,) = runs(conn, "invoice_generation")
    assert run[0] == "succeeded", run
    inv = iq.get(conn, run[3]["invoice_id"])
    assert inv["flags"] == [] and inv["total"] == 52000
    (ln,) = inv["lines"]
    assert ln["amount"] == 52000 and "Admin guide" in ln["description"] and "Portal for Acme" in ln["description"]
    assert inv["sources"]["proposal.line.1"]["text"].endswith("= 52,000 USD")
    assert inv["sources"]["deal.value"]["value"]["amount"] == 52000
    assert set(conn.execute("select source_ids from proposal_line_items").fetchone()[0]) >= {"deal.value", "facts.deliverables"}
