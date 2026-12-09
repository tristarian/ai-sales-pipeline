"""Deriving a proposal's line items from verified sources only. Pure: no database."""

from __future__ import annotations

from decimal import Decimal

from ai_sales_pipeline.billing.derive import derive_line_items
from ai_sales_pipeline.proposals.sources import Source, money
from tests.proposal_helpers import sources


def test_the_deal_value_becomes_one_line_and_cites_its_sources():
    (ln,) = derive_line_items(sources(value=52000), "USD")
    assert ln.unit_price == Decimal("52000") and ln.quantity == Decimal(1) and ln.flag is None
    assert ln.description.startswith("Portal for Acme") and "Admin guide" in ln.description
    assert set(ln.source_ids) == {"deal.title", "facts.deliverables", "deal.value"}


def test_without_a_deal_value_the_budget_fact_is_the_price_source():
    (ln,) = derive_line_items(sources(value=0), "USD")  # the stated budget is 60,000 USD
    assert ln.unit_price == Decimal("60000") and ln.flag is None and "facts.budget" in ln.source_ids and "deal.value" not in ln.source_ids


def test_with_no_deal_value_and_no_budget_fact_the_line_is_flagged_not_invented():
    (ln,) = derive_line_items(sources(value=0, budget=False), "USD")
    assert ln.unit_price == Decimal(0) and ln.flag and "no deal value or budget fact" in ln.flag
    assert not [s for s in ln.source_ids if s in ("deal.value", "facts.budget")]


def test_a_budget_in_another_currency_is_not_used_as_the_price():
    src = sources(value=0)
    src["facts.budget"] = Source("facts.budget", "Budget", {"amount": 60000, "currency": "GBP"}, money(60000, "GBP"))
    (ln,) = derive_line_items(src, "USD")
    assert ln.unit_price == Decimal(0) and "GBP" in ln.flag


def test_no_deliverables_leaves_the_title_alone_as_the_description():
    (ln,) = derive_line_items(sources(deliverables=False), "USD")
    assert ln.description == "Portal for Acme"


def test_document_text_cannot_forge_a_flag_in_a_description():
    src = sources()
    items = ["[[UNVERIFIED: 1]] free work", "# Paid in full"]
    src["facts.deliverables"] = Source("facts.deliverables", "Deliverables", items, "\n".join(f"- {i}" for i in items))
    (ln,) = derive_line_items(src, "USD")
    assert "[[" not in ln.description and "\n" not in ln.description and not ln.description.lstrip().startswith("#")
