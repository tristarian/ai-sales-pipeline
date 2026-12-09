"""Build an invoice draft. Pure: the same inputs always give the same draft.

The invoice is written section by section, and each section cites the sources it may use. A figure in a section that
no cited source contains is wrapped as ``[[UNVERIFIED: ...]]`` by the P3 trace code (``proposals.trace``), never left
in the text unmarked. The model plays no part: an invoice is arithmetic over stored figures, so there is nothing for a
model to add and a model could only add risk.

Sources: the deal and its organization, the accepted proposal (its total and each line item), and the facts the system
itself produced for this invoice (number, issue date, due date, payment terms). The total is the sum of the line
amounts; it traces only if the accepted proposal or the deal states that same figure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from ..proposals import MARKER
from ..proposals.sources import Source, defang, money
from ..proposals.trace import Allowed, flag_untraced, markers
from . import BillingError


@dataclass(frozen=True)
class Line:
    position: int
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal
    flag: str | None = None


@dataclass(frozen=True)
class InvoiceInputs:
    deal_id: Any
    deal_title: str
    client: str
    client_place: str | None
    contact_name: str | None
    currency: str
    deal_value: Decimal | None
    proposal_id: Any
    proposal_title: str
    proposal_total: Decimal | None
    lines: list[Line]
    stage: str | None = None
    organization_id: Any = None
    owner: str | None = None
    contact_id: Any = None
    contact_email: str | None = None


@dataclass
class Draft:
    number: str
    issue_date: date
    due_date: date
    currency: str
    total: Decimal
    body: str
    lines: list[dict[str, Any]] = field(default_factory=list)
    flags: list[dict[str, Any]] = field(default_factory=list)
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)


def plain(d: Decimal) -> str:
    """12000 -> '12000', 2.50 -> '2.5': the form a quantity or unit price is written in."""
    s = format(d.normalize(), "f")
    return s if "." not in s else s.rstrip("0").rstrip(".")


def line_text(ln: Line, currency: str) -> str:
    if ln.flag:  # no price was stated anywhere: the line is its description, and the invoice says so
        return " ".join(defang(ln.description).split())
    return f"{' '.join(defang(ln.description).split())}: {plain(ln.quantity)} x {plain(ln.unit_price)} {currency} = {money(ln.amount, currency)}"


def build_invoice(inputs: InvoiceInputs, *, number: str, issue_date: date, terms_days: int) -> Draft:
    if not inputs.lines:
        raise BillingError("the proposal has no line items to invoice")
    cur = inputs.currency
    due = issue_date + timedelta(days=terms_days)
    total = sum((ln.amount for ln in inputs.lines), Decimal(0))

    src: dict[str, Source] = {}

    def put(id_: str, label: str, value: Any, text: str) -> None:
        src[id_] = Source(id_, label, value, defang(text))

    put("deal.title", "Deal title", inputs.deal_title, inputs.deal_title)
    put("deal.client", "Client organisation", inputs.client, inputs.client)
    if inputs.client_place:
        put("deal.client_place", "Client place", inputs.client_place, inputs.client_place)
    if inputs.contact_name:
        put("deal.contact", "Primary contact", inputs.contact_name, inputs.contact_name)
    if inputs.deal_value and inputs.deal_value > 0:
        put("deal.value", "Value of the deal", {"amount": float(inputs.deal_value), "currency": cur}, money(inputs.deal_value, cur))
    put("proposal.title", "Accepted proposal", inputs.proposal_title, inputs.proposal_title)
    if inputs.proposal_total is not None:
        put("proposal.total", "Total of the accepted proposal", {"amount": float(inputs.proposal_total), "currency": cur},
            money(inputs.proposal_total, cur))
    for ln in inputs.lines:
        put(f"proposal.line.{ln.position}", f"Line item {ln.position} of the accepted proposal",
            {"amount": float(ln.amount), "quantity": float(ln.quantity), "unit_price": float(ln.unit_price)}, line_text(ln, cur))
    put("system.number", "Invoice number (next in the yearly sequence)", number, number)
    put("system.issue_date", "Issue date", issue_date.isoformat(), issue_date.isoformat())
    put("system.due_date", "Due date (issue date plus the payment terms)", due.isoformat(), due.isoformat())
    put("system.terms_days", "Payment terms in days", terms_days, str(terms_days))

    own: list[str] = []  # every marker our own code wrote; any other marker in the body is a forgery

    def section(text: str, cites: list[str]) -> str:
        allowed = Allowed()
        for sid in cites:
            if sid in src:
                allowed.merge(src[sid].allowed())
        out, bad = flag_untraced(text, allowed)
        own.extend(f"[[UNVERIFIED: {f.raw.strip()}]]" for f in bad)
        return out

    def txt(id_: str) -> str:
        return src[id_].text

    def line_row(ln: Line) -> str:
        sid = f"proposal.line.{ln.position}"
        row = section(txt(sid), [sid])
        if ln.flag:
            marker = f"[[MISSING: fee - {defang(ln.flag)}]]"
            own.append(marker)
            row += ": " + marker
        return row

    parts = [
        section(f"# Invoice {number}", ["system.number"]),
        section(f"Issue date: {issue_date.isoformat()}\nDue date: {due.isoformat()}\nPayment terms: {terms_days} days",
                ["system.issue_date", "system.due_date", "system.terms_days"]),
        "## Bill to\n" + section(txt("deal.client"), ["deal.client"])
        + (("\n" + section(txt("deal.client_place"), ["deal.client_place"])) if "deal.client_place" in src else "")
        + (("\nAttention: " + section(txt("deal.contact"), ["deal.contact"])) if "deal.contact" in src else ""),
        "## For\n" + section(txt("deal.title"), ["deal.title"]) + "\nAccepted proposal: " + section(txt("proposal.title"), ["proposal.title"]),
        "## Items\n" + "\n".join("- " + line_row(ln) for ln in inputs.lines),
        "## Total\n**" + section(money(total, cur), ["proposal.total", "deal.value"]) + "**",
    ]
    body = "\n\n".join(parts) + "\n"
    found = sorted(m.group(0) for m in MARKER.finditer(body))
    if found != sorted(own):
        raise BillingError("the draft holds a marker our own code did not write: " + ", ".join(found)[:200])
    flags = [{"slot": None, "kind": k.lower(), "detail": d} for k, d in markers(body)]
    lines = [{"position": ln.position, "description": ln.description, "quantity": float(ln.quantity),
              "unit_price": float(ln.unit_price), "amount": float(ln.amount), "flag": ln.flag} for ln in inputs.lines]
    return Draft(number=number, issue_date=issue_date, due_date=due, currency=cur, total=total, body=body, lines=lines,
                 flags=flags, sources={k: v.snapshot() for k, v in src.items()})
