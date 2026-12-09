"""The evidence check: a field survives only if the line(s) it cites contain its value.

Everything the model says is a claim. A claim is kept only when (1) it cites at least one real line,
(2) the cited lines are not instruction-like text, and (3) the cited lines contain the value
(text for strings and names, the number and currency for money, the calendar date for dates).
List fields are checked item by item; an item the citation does not contain is removed, and a field with
no item left is dropped. Whatever is removed is recorded in ``dropped`` with the reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from . import FIELDS
from .render import Line

_SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR"}
_MONEY = re.compile(
    r"(?P<sym>[$£€])?\s?(?P<pre>\b[A-Z]{3}\b)?\s?(?P<num>\d[\d,]*(?:\.\d+)?)\s?(?P<k>[kK]\b)?\s?(?P<post>\b[A-Z]{3}\b)?")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_TEXT_DATES = [
    (re.compile(rf"\b({_MONTHS}) (\d{{1,2}}), (\d{{4}})\b"), "%B %d, %Y"),
    (re.compile(rf"\b(\d{{1,2}}) ({_MONTHS}) (\d{{4}})\b"), "%d %B %Y"),
    (re.compile(r"\b(\d{1,2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{4})\b"), "%d %b %Y"),
]


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().strip(".,;:!?\"'").lower()


def money_candidates(text: str) -> list[tuple[int, str | None]]:
    """(amount, currency or None) for every amount written in the text."""
    out: list[tuple[int, str | None]] = []
    for m in _MONEY.finditer(text):
        try:
            num = float(m["num"].replace(",", ""))
        except ValueError:
            continue
        if m["k"]:
            num *= 1000
        cur = _SYMBOLS.get(m["sym"] or "") or m["pre"] or m["post"]
        out.append((int(round(num)), cur))
    return out


def dates_in(text: str) -> set[date]:
    found: set[date] = set()
    for m in _ISO.finditer(text):
        try:
            found.add(date(int(m[1]), int(m[2]), int(m[3])))
        except ValueError:
            pass
    for rx, fmt in _TEXT_DATES:
        for m in rx.finditer(text):
            try:
                found.add(datetime.strptime(m[0], fmt).date())
            except ValueError:
                pass
    return found


@dataclass
class VerifiedField:
    value: Any
    citations: list[dict[str, Any]]


@dataclass
class Verified:
    fields: dict[str, VerifiedField] = field(default_factory=dict)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    suspicious_lines: list[int] = field(default_factory=list)


def _strings(raw: Any) -> list[str] | None:
    if not isinstance(raw, list) or not raw:
        return None
    items = [x.strip() for x in raw if isinstance(x, str) and x.strip()]
    return items or None


def _check_scope(raw: dict, cited: str):
    v = raw.get("value")
    if isinstance(v, str) and v.strip() and norm(v) in norm(cited):
        return v.strip(), []
    return None, []


def _check_list(key: str):
    def check(raw: dict, cited: str):
        items = _strings(raw.get(key))
        if items is None:
            return None, []
        keep = [x for x in items if norm(x) in norm(cited)]
        gone = [x for x in items if x not in keep]
        return (keep or None), gone
    return check


def _check_budget(raw: dict, cited: str):
    amount, cur = raw.get("amount"), str(raw.get("currency") or "").upper()
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not cur:
        return None, []
    for amt, found_cur in money_candidates(cited):
        if amt == int(amount) and found_cur == cur:
            return {"amount": int(amount), "currency": cur}, []
    return None, []


def _check_dates(raw: dict, cited: str):
    present = dates_in(cited)
    value: dict[str, str] = {}
    gone: list[str] = []
    for role in ("kickoff", "deadline"):
        v = raw.get(role)
        if not v:
            continue
        try:
            d = date.fromisoformat(str(v))
        except ValueError:
            gone.append(str(v))
            continue
        (value.__setitem__(role, d.isoformat()) if d in present else gone.append(str(v)))
    return (value or None), gone


def _check_people(raw: dict, cited: str):
    people = raw.get("people")
    if not isinstance(people, list) or not people:
        return None, []
    keep, gone = [], []
    for p in people:
        name = (p.get("name") if isinstance(p, dict) else None) or ""
        title = (p.get("title") if isinstance(p, dict) else None) or None
        if not isinstance(name, str) or not name.strip():
            continue
        ok = norm(name) in norm(cited) and (title is None or (isinstance(title, str) and norm(title) in norm(cited)))
        (keep if ok else gone).append({"name": name.strip(), "title": title.strip() if isinstance(title, str) else None})
    return (keep or None), [g["name"] for g in gone]


CHECKS = {
    "scope": _check_scope,
    "deliverables": _check_list("values"),
    "constraints": _check_list("values"),
    "budget": _check_budget,
    "dates": _check_dates,
    "decision_makers": _check_people,
}


def _line_numbers(raw: Any) -> list[int]:
    out: list[int] = []
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, str):
            x = x.strip().lstrip("Ll")
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n not in out:
            out.append(n)
    return out


def verify(lines: list[Line], answer: dict[str, Any]) -> Verified:
    by_no = {ln.no: ln for ln in lines}
    result = Verified(suspicious_lines=[ln.no for ln in lines if ln.suspicious])
    for name in FIELDS:
        raw = answer.get(name)
        if not isinstance(raw, dict):
            continue
        cited_nos = [n for n in _line_numbers(raw.get("lines")) if n in by_no]
        if not cited_nos:
            result.dropped.append({"field": name, "reason": "no_citation"})
            continue
        usable = [n for n in cited_nos if not by_no[n].suspicious]
        if not usable:
            result.dropped.append({"field": name, "reason": "cites_instruction_text", "lines": cited_nos})
            continue
        cited = " ".join(by_no[n].text for n in usable)
        value, gone = CHECKS[name](raw, cited)
        if value is None:
            result.dropped.append({"field": name, "reason": "value_not_in_citation"})
            continue
        for item in gone:
            result.dropped.append({"field": name, "reason": "value_not_in_citation", "item": item})
        result.fields[name] = VerifiedField(value, [{"line": n, "text": by_no[n].text} for n in usable])
    return result
