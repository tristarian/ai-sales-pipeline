"""The source fields a proposal may be written from: verified deal fields and the deal-level merge of the fields
extracted from the client's documents (each of which carries the lines it was read from).

Nothing else is a source. Every source has an id (``deal.value``, ``facts.scope`` ...); a slot cites ids, and a
figure in the slot's text must be one the cited sources contain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg

from . import MARKER
from .trace import Allowed

_SECTION = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]*")


def defang(text: str) -> str:
    """Text that came from a document or the model must not be able to forge a flag marker or add a heading."""
    while "[[" in text or "]]" in text:  # repeat: "[[[x]]]" must not rebuild a marker after one pass
        text = text.replace("[[", "[ [").replace("]]", "] ]")
    return _SECTION.sub("", text)


def money(amount: Any, currency: str) -> str:
    d = Decimal(str(amount))
    body = f"{d:,.0f}" if d == d.to_integral_value() else f"{d:,.2f}"
    return f"{body} {currency}"


@dataclass(frozen=True)
class Source:
    id: str
    label: str
    value: Any
    text: str

    def allowed(self) -> Allowed:
        a = Allowed()
        a.add_text(self.text)
        a.add_value(self.value)
        return a

    def snapshot(self) -> dict[str, Any]:
        return {"label": self.label, "value": self.value, "text": self.text}

    @classmethod
    def from_snapshot(cls, id_: str, snap: dict[str, Any]) -> "Source":
        return cls(id_, snap["label"], snap["value"], snap["text"])


def _list_text(items: list[str]) -> str:
    return "\n".join(f"- {str(i).strip()}" for i in items)


def load_sources(conn: psycopg.Connection, deal_id: Any) -> dict[str, Source]:
    row = conn.execute(
        "select d.title, d.value, d.currency, d.expected_close, o.name, c.full_name "
        "from deals d join organizations o on o.id = d.organization_id "
        "left join contacts c on c.id = d.primary_contact_id where d.id = %s", (deal_id,)).fetchone()
    if row is None:
        raise LookupError(f"deal {deal_id} not found")
    title, value, currency, close, client, contact = row
    out: dict[str, Source] = {}

    def put(id_: str, label: str, val: Any, text: str) -> None:
        out[id_] = Source(id_, label, val, defang(text))

    put("deal.title", "Deal title", title, title)
    put("deal.client", "Client organisation", client, client)
    if contact:
        put("deal.contact", "Primary contact", contact, contact)
    if value and Decimal(value) > 0:
        put("deal.value", "Proposed value of the deal", {"amount": float(value), "currency": currency},
            money(value, currency))
    if close:
        put("deal.expected_close", "Expected close date", close.isoformat(), close.isoformat())
    for field, found, val in conn.execute(
            "select field, found, value from deal_facts where deal_id = %s and found order by field", (deal_id,)):
        if not found or val is None:
            continue
        if field == "scope" and isinstance(val, str) and val.strip():
            put("facts.scope", "Project scope (from the client's documents)", val, val)
        elif field == "deliverables" and isinstance(val, list) and val:
            put("facts.deliverables", "Deliverables the client listed", val, _list_text(val))
        elif field == "budget" and isinstance(val, dict) and "amount" in val:
            put("facts.budget", "Budget the client stated", val, money(val["amount"], str(val.get("currency", ""))))
        elif field == "dates" and isinstance(val, dict):
            for role in ("kickoff", "deadline"):
                if val.get(role):
                    put(f"facts.dates.{role}", f"{role.capitalize()} date the client stated", val[role], str(val[role]))
        elif field == "decision_makers" and isinstance(val, list) and val:
            lines = [f"{p['name']}, {p['title']}" if p.get("title") else str(p["name"]) for p in val]
            put("facts.decision_makers", "Decision-makers the client named", val, _list_text(lines))
        elif field == "constraints" and isinstance(val, list) and val:
            put("facts.constraints", "Constraints the client set", val, _list_text(val))
    return out


__all__ = ["Source", "load_sources", "defang", "money", "MARKER"]
