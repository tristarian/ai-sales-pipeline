"""Line items of a proposal. They are the only place an invoice amount comes from, and they change only while the
proposal is a draft (the database refuses anything else)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg

from . import BillingError


def add_line_item(conn: psycopg.Connection, proposal_id: Any, description: str, quantity: Any, unit_price: Any) -> Any:
    """Append a line to a draft proposal; returns its id. The amount is quantity x unit price, computed by the database."""
    if not (description or "").strip():
        raise BillingError("a line item needs a description")
    with conn.transaction():
        pos = conn.execute("select coalesce(max(position), 0) + 1 from proposal_line_items where proposal_id = %s",
                           (proposal_id,)).fetchone()[0]
        return conn.execute(
            "insert into proposal_line_items (proposal_id, position, description, quantity, unit_price) "
            "values (%s,%s,%s,%s,%s) returning id",
            (proposal_id, pos, description.strip(), Decimal(str(quantity)), Decimal(str(unit_price)))).fetchone()[0]


def update_line_item(conn: psycopg.Connection, line_id: Any, *, description: str | None = None, quantity: Any = None,
                     unit_price: Any = None) -> None:
    """Change a line of a draft proposal. A person who sets a line's values has resolved its flag, so it is cleared.
    The database refuses the change once the proposal has left draft."""
    if description is not None and not description.strip():
        raise BillingError("a line item needs a description")
    n = conn.execute(
        "update proposal_line_items set description = coalesce(%s, description), quantity = coalesce(%s, quantity), "
        "unit_price = coalesce(%s, unit_price), flag = null where id = %s returning id",
        (description.strip() if description else None, None if quantity is None else Decimal(str(quantity)),
         None if unit_price is None else Decimal(str(unit_price)), line_id)).fetchone()
    if n is None:
        raise BillingError(f"line item {line_id} not found")


def remove_line_item(conn: psycopg.Connection, line_id: Any) -> None:
    if conn.execute("delete from proposal_line_items where id = %s returning id", (line_id,)).fetchone() is None:
        raise BillingError(f"line item {line_id} not found")
