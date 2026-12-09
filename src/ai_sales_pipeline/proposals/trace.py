"""Figure tracing: every number, amount, date and spelled-out count in a text must trace to a source or be flagged.

``find_figures`` lists what looks like a figure. ``Allowed`` is the set of figures the cited sources contain.
``flag_untraced`` wraps each figure that is not in the set as ``[[UNVERIFIED: <figure>]]``, so it is never left
in the text unmarked. Already-marked text is not scanned again, so the pass is idempotent.

What counts as a figure: digit numbers (with thousands commas, decimals, k/m/bn or thousand/million/billion
suffixes, percent signs are just the number), calendar dates (ISO, "14 March 2027", "March 14, 2027"),
month-and-year, and spelled counts from two upwards (one is left alone: it is a pronoun as often as a count).
Derived values are not traced: a duration computed from two dates, a sum or a split is flagged, by design.
Two cheap derivations are allowed because they are readable straight off the source: the year of a source
date, and the number of items in a source list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from . import MARKER

_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
_MONTH_RX = "|".join(m.capitalize() for m in _MONTHS) + "|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec"
_ORD = r"(?:st|nd|rd|th)?"
_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DMY = re.compile(rf"(?<!\d)(\d{{1,2}}){_ORD}\s+(?:of\s+)?({_MONTH_RX})\.?,?\s+(\d{{4}})(?!\d)", re.I)
_MDY = re.compile(rf"\b({_MONTH_RX})\.?\s+(\d{{1,2}}){_ORD},?\s+(\d{{4}})(?!\d)", re.I)
_MY = re.compile(rf"\b({_MONTH_RX})\.?,?\s+(\d{{4}})(?!\d)", re.I)
_NUM = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?:\s?(thousand|million|billion)\b|(k|m|bn)\b)?", re.I)
_LEFTOVER = re.compile(r"\.?\d[\d.,]*")
_LIST_MARK = re.compile(r"(?m)^([ \t]*)(\d+)([.)])(?=[ \t])")
_WORDS = {w: n for n, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split(), start=2)}
_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
               "hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000, "dozen": 12})
_WORD_RX = re.compile(r"\b(" + "|".join(_WORDS) + r")\b", re.I)
_MULT = {"k": 1000, "thousand": 1000, "m": 1_000_000, "million": 1_000_000, "bn": 1_000_000_000, "billion": 1_000_000_000}


def _month_no(name: str) -> int:
    n = name.lower().rstrip(".")
    for i, m in enumerate(_MONTHS, 1):
        if m == n or m[:3] == n[:3]:
            return i
    raise ValueError(name)


@dataclass(frozen=True)
class Figure:
    raw: str
    start: int
    end: int
    kind: str  # date | month | number | word
    value: Any  # ISO string | (year, month) | Decimal | the raw text of a figure no pattern could read


def _mask(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def find_figures(text: str) -> list[Figure]:
    """Figures outside ``[[...]]`` flag markers and outside ordered-list markers, in text order."""
    s = text
    for m in MARKER.finditer(text):
        s = _mask(s, m.start(), m.end())
    s = _LIST_MARK.sub(lambda m: m.group(1) + " " * (len(m.group(2)) + len(m.group(3))), s)
    out: list[Figure] = []

    def take(rx: re.Pattern[str], kind: str, make) -> None:
        nonlocal s
        for m in list(rx.finditer(s)):
            try:
                value = make(m)
            except (ValueError, InvalidOperation):
                continue
            out.append(Figure(s[m.start():m.end()], m.start(), m.end(), kind, value))
            s = _mask(s, m.start(), m.end())

    take(_ISO, "date", lambda m: date(int(m[1]), int(m[2]), int(m[3])).isoformat())
    take(_DMY, "date", lambda m: date(int(m[3]), _month_no(m[2]), int(m[1])).isoformat())
    take(_MDY, "date", lambda m: date(int(m[3]), _month_no(m[1]), int(m[2])).isoformat())
    take(_MY, "month", lambda m: (int(m[2]), _month_no(m[1])))

    def number(m: re.Match[str]) -> Decimal:
        value = Decimal(m[1].replace(",", "") + ("." + m[2] if m[2] else ""))
        suffix = (m[3] or m[4] or "").lower()
        return value * _MULT[suffix] if suffix else value

    take(_NUM, "number", number)
    take(_WORD_RX, "word", lambda m: Decimal(_WORDS[m[1].lower()]))

    # Fail closed: a digit no pattern above claimed (".5", "$.75", "1.2.3") is still a figure, and never traces.
    for m in list(_LEFTOVER.finditer(s)):
        raw = m[0].rstrip(".,")
        out.append(Figure(raw, m.start(), m.start() + len(raw), "number", raw))
        s = _mask(s, m.start(), m.end())
    return sorted(out, key=lambda f: f.start)


@dataclass
class Allowed:
    """The figures a set of cited sources contains."""

    numbers: set[Decimal] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    raws: set[str] = field(default_factory=set)  # figures that could not be read as numbers: traced only by exact text

    def add_text(self, text: str) -> None:
        for f in find_figures(text):
            if f.kind == "date":
                self.dates.add(f.value)
            elif f.kind == "month":
                pass
            elif isinstance(f.value, str):
                self.raws.add(f.value)
            else:
                self.numbers.add(f.value)

    def add_value(self, value: Any) -> None:
        """Structured values: a money dict contributes its amount, a list its length, a number itself."""
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float, Decimal)):
            self.numbers.add(Decimal(str(value)))
        elif isinstance(value, dict):
            for key in ("amount",):
                if isinstance(value.get(key), (int, float, Decimal)):
                    self.numbers.add(Decimal(str(value[key])))
        elif isinstance(value, list):
            self.numbers.add(Decimal(len(value)))

    def merge(self, other: "Allowed") -> None:
        self.numbers |= other.numbers
        self.dates |= other.dates
        self.raws |= other.raws

    def _months(self) -> set[tuple[int, int]]:
        return {(int(d[:4]), int(d[5:7])) for d in self.dates}

    def _years(self) -> set[Decimal]:
        return {Decimal(int(d[:4])) for d in self.dates}

    def traces(self, f: Figure) -> bool:
        if f.kind == "date":
            return f.value in self.dates
        if f.kind == "month":
            return f.value in self._months()
        if isinstance(f.value, str):
            return f.value in self.raws
        return f.value in self.numbers or f.value in self._years()


def untraced(text: str, allowed: Allowed) -> list[Figure]:
    return [f for f in find_figures(text) if not allowed.traces(f)]


def flag_untraced(text: str, allowed: Allowed) -> tuple[str, list[Figure]]:
    """Wrap every figure that does not trace as [[UNVERIFIED: <figure>]]; return the new text and those figures."""
    bad = untraced(text, allowed)
    for f in reversed(bad):
        text = text[:f.start] + f"[[UNVERIFIED: {f.raw.strip()}]]" + text[f.end:]
    return text, bad


def markers(text: str) -> list[tuple[str, str]]:
    return [(m[1], m[2]) for m in MARKER.finditer(text)]
