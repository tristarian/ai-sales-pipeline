"""Derive a proposal's line items from verified sources only (the same source fields the proposal text is written from).

One fixed-price line per proposal: its description is the deal title and the deliverables the client listed (P2), and its
price is the deal's value. Without a deal value the budget the client stated is used, if it is in the deal's currency.
Without either, the line is written with a price of 0 and a flag, never a guessed figure; a person sets the price while
the proposal is a draft. Nothing is split, summed or estimated: the deliverables carry no prices in the documents, so no
price is spread across them.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..proposals.sources import Source, defang, money
from ..proposals.trace import Allowed, flag_untraced, markers
from . import BillingError


@dataclass(frozen=True)
class LineSpec:
    description: str
    quantity: Decimal
    unit_price: Decimal
    source_ids: list[str]
    flag: str | None = None

    @property
    def amount(self) -> Decimal:
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))


def _clean(text: str) -> str:
    return " ".join(defang(str(text)).split())


def derive_line_items(sources: dict[str, Source], currency: str) -> list[LineSpec]:
    if "deal.title" not in sources:
        raise BillingError("a proposal needs a deal title to describe its line items")
    ids = ["deal.title"]
    description = _clean(sources["deal.title"].text)
    items = sources["facts.deliverables"].value if "facts.deliverables" in sources else None
    if isinstance(items, list) and items:
        description += ": " + "; ".join(_clean(i) for i in items)
        ids.append("facts.deliverables")

    price, flag = None, None
    value, budget = sources.get("deal.value"), sources.get("facts.budget")
    if value is not None:
        price = Decimal(str(value.value["amount"]))
        ids.append("deal.value")
    elif budget is not None and isinstance(budget.value, dict) and "amount" in budget.value:
        if str(budget.value.get("currency", "")) == currency:
            price = Decimal(str(budget.value["amount"]))
            ids.append("facts.budget")
        else:
            flag = f"the stated budget is in {budget.value.get('currency')} but the deal is in {currency}: no price source"
    if price is None:
        flag = flag or "no deal value or budget fact states a price"
        price = Decimal(0)
    return [LineSpec(description, Decimal(1), price, ids, flag)]


def fees_section(specs: list[LineSpec], sources: dict[str, Source], currency: str) -> tuple[str, list[dict]]:
    """The "Fees" text appended to a draft proposal, with every figure traced to the sources its line cites (the P3 trace
    code), and the flags it contains."""
    rows = []
    for ln in specs:
        if ln.flag:
            rows.append(f"- {ln.description}: [[MISSING: fee - {defang(ln.flag)}]]")
            continue
        allowed = Allowed()
        for sid in ln.source_ids:
            allowed.merge(sources[sid].allowed())
        text, _ = flag_untraced(f"- {ln.description}: {money(ln.amount, currency)}", allowed)
        rows.append(text)
    text = "## Fees\n" + "\n".join(rows) + "\n"
    return text, [{"slot": "fees", "kind": k.lower(), "detail": d} for k, d in markers(text)]
