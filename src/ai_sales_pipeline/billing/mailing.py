"""The email that carries an invoice. It is queued pending, approved by a person, and sent by the outbox with the PDF
attached; this module only drafts it, from the invoice's own stored fields."""

from __future__ import annotations

from typing import Any

import psycopg

from .. import outbox
from ..proposals.generate import recheck
from . import BillingError
from .queue import get, require_approved

SUBJECT = "Invoice {number}"
BODY = ("Hello {first},\n\nPlease find invoice {number} attached, for {deal}.\n"
        "The total is {total} {currency}, due on {due}.\n\nKind regards,\n{sender}\n")


def queue_invoice_email(conn: psycopg.Connection, invoice_id: Any, actor: str) -> Any:
    """Draft the email for an approved invoice to the deal's primary contact. One email per invoice."""
    inv = get(conn, invoice_id)
    require_approved(inv)
    row = conn.execute("select c.id, c.full_name, c.email, d.title from deals d left join contacts c on c.id = d.primary_contact_id "
                       "where d.id = %s", (inv["deal_id"],)).fetchone()
    contact_id, name, email, deal = row
    if not email:
        raise BillingError(f"the deal has no primary contact with an email address; invoice {inv['number']} cannot be queued")
    body = BODY.format(first=(name or "there").split()[0], number=inv["number"], deal=deal, total=f"{inv['total']:,.2f}".removesuffix(".00"),
                       currency=inv["currency"], due=inv["due_date"].isoformat(), sender=actor)
    # every figure in the email must be one the invoice's own sources contain (the same trace as the invoice itself)
    checked, flags = recheck(body, inv["sources"])
    if flags:
        raise BillingError("the email text holds a figure that the invoice's sources do not: " + ", ".join(f["detail"] for f in flags))
    if conn.execute("select 1 from outbound_messages where invoice_id = %s and status <> 'cancelled'", (invoice_id,)).fetchone():
        raise BillingError(f"invoice {inv['number']} already has an email queued or sent")
    return outbox.queue_message(conn, kind="invoice", to=email, subject=SUBJECT.format(number=inv["number"]), body=body, actor=actor,
                                deal_id=inv["deal_id"], contact_id=contact_id, invoice_id=invoice_id)
