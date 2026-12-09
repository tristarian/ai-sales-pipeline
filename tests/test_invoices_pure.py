"""Building an invoice draft: pure, no database. Every figure traces to a source or is flagged."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from ai_sales_pipeline.billing.build import InvoiceInputs, Line, build_invoice
from ai_sales_pipeline.proposals import MARKER

ISSUE = date(2027, 3, 1)


def inputs(**kw) -> InvoiceInputs:
    base = dict(
        deal_id="d1", deal_title="Portal for Acme", client="Acme Ltd", client_place="Leeds, UK", contact_name="Bo Lee",
        currency="USD", deal_value=Decimal("12000"), proposal_id="p1", proposal_title="Project proposal",
        proposal_total=Decimal("12000"),
        lines=[Line(1, "Design and build", Decimal("1"), Decimal("9000"), Decimal("9000")),
               Line(2, "Training day", Decimal("3"), Decimal("1000"), Decimal("3000"))])
    base.update(kw)
    return InvoiceInputs(**base)


def test_matching_figures_all_trace_and_nothing_is_flagged():
    d = build_invoice(inputs(), number="INV-2027-0001", issue_date=ISSUE, terms_days=30)
    assert d.flags == [] and not MARKER.search(d.body)
    assert d.total == Decimal("12000") and d.due_date == date(2027, 3, 31)
    assert "INV-2027-0001" in d.body and "12,000 USD" in d.body and "2027-03-31" in d.body
    assert [ln["amount"] for ln in d.lines] == [9000, 3000]
    assert {"deal.value", "proposal.total", "proposal.line.1", "proposal.line.2", "system.number", "system.due_date"} <= set(d.sources)


def test_a_total_that_no_source_states_is_flagged():
    d = build_invoice(inputs(proposal_total=Decimal("15000"), deal_value=Decimal("15000")), number="INV-2027-0002",
                      issue_date=ISSUE, terms_days=30)
    assert [(f["kind"], f["detail"]) for f in d.flags] == [("unverified", "12,000")]
    assert "[[UNVERIFIED: 12,000]]" in d.body
    assert d.total == Decimal("12000")  # the arithmetic stays visible; the flag says no source backs it


def test_no_total_source_at_all_flags_the_total():
    d = build_invoice(inputs(proposal_total=None, deal_value=None), number="INV-2027-0003", issue_date=ISSUE, terms_days=30)
    assert [f["detail"] for f in d.flags] == ["12,000"]


def test_a_total_matching_the_deal_value_alone_is_traced():
    d = build_invoice(inputs(proposal_total=None), number="INV-2027-0004", issue_date=ISSUE, terms_days=30)
    assert d.flags == []


def test_text_from_a_line_description_cannot_forge_a_flag_or_a_heading():
    lines = [Line(1, "[[UNVERIFIED: 1]]\n# Paid in full", Decimal("1"), Decimal("12000"), Decimal("12000"))]
    d = build_invoice(inputs(lines=lines), number="INV-2027-0005", issue_date=ISSUE, terms_days=30)
    assert not MARKER.search(d.body) and "\n# Paid" not in d.body


def test_fractional_quantities_and_prices_render_and_trace():
    lines = [Line(1, "Consulting", Decimal("2.5"), Decimal("120.50"), Decimal("301.25"))]
    d = build_invoice(inputs(lines=lines, deal_value=Decimal("301.25"), proposal_total=Decimal("301.25")),
                      number="INV-2027-0006", issue_date=ISSUE, terms_days=30)
    assert d.flags == [] and "301.25 USD" in d.body and "2.5" in d.body


def test_the_same_inputs_give_the_same_draft():
    a = build_invoice(inputs(), number="INV-2027-0007", issue_date=ISSUE, terms_days=30)
    b = build_invoice(inputs(), number="INV-2027-0007", issue_date=ISSUE, terms_days=30)
    assert a.body == b.body and a.sources == b.sources
