"""Read what an invoice is drafted from: the deal, its organization and contact, the accepted proposal and its line items."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg

from . import BillingError
from .build import InvoiceInputs, Line


def load_inputs(conn: psycopg.Connection, deal_id: Any) -> InvoiceInputs:
    """The accepted proposal is the deal's most recent proposal that a person approved (a sent one first). A deal with
    none, or whose proposal has no line items, cannot be invoiced: that raises, and the run is recorded as failed."""
    row = conn.execute(
        "select d.title, d.stage, d.value, d.currency, d.owner, o.id, o.name, o.city, o.country, c.id, c.full_name, c.email "
        "from deals d join organizations o on o.id = d.organization_id "
        "left join contacts c on c.id = d.primary_contact_id where d.id = %s", (deal_id,)).fetchone()
    if row is None:
        raise BillingError(f"deal {deal_id} not found")
    title, stage, value, currency, owner, org_id, org, city, country, contact_id, contact, email = row
    prop = conn.execute(
        "select id, title, total_value from proposals where deal_id = %s and status in ('approved', 'sent') "
        "order by (status = 'sent') desc, reviewed_at desc nulls last, created_at desc, id limit 1", (deal_id,)).fetchone()
    if prop is None:
        raise BillingError(f"deal {deal_id} has no approved proposal to invoice")
    lines = [Line(p, d, q, u, a, f) for p, d, q, u, a, f in conn.execute(
        "select position, description, quantity, unit_price, amount, flag from proposal_line_items where proposal_id = %s order by position",
        (prop[0],))]
    if not lines:
        raise BillingError(f"the approved proposal {prop[0]} has no line items to invoice")
    place = ", ".join(x for x in (city, country) if x) or None
    return InvoiceInputs(
        deal_id=deal_id, deal_title=title, client=org, client_place=place, contact_name=contact, currency=currency,
        deal_value=Decimal(value) if value is not None else None, proposal_id=prop[0], proposal_title=prop[1],
        proposal_total=Decimal(prop[2]) if prop[2] is not None else None, lines=lines, stage=stage,
        organization_id=org_id, owner=owner, contact_id=contact_id, contact_email=email)
