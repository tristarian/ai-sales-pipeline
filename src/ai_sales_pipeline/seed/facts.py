"""Surface forms of money and dates, and the parsers that read them back.

The generator writes amounts and dates in mixed styles; the parsers here are the
inverse, used by the tests and later by the extraction benchmark to normalise values.
"""

from __future__ import annotations

import random
import re
from datetime import date, datetime

SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR"}
SYMBOL_FOR = {v: k for k, v in SYMBOLS.items()}
CODES = {"USD", "GBP", "EUR", "CAD"}

_MONEY = re.compile(
    r"^(?:(?P<sym>[$£€])|(?P<pre>[A-Z]{3})\s?)?(?P<num>\d[\d,]*(?:\.\d+)?)(?P<k>[kK])?(?:\s?(?P<post>[A-Z]{3}))?$"
)


def format_money(amount: int, currency: str, rng: random.Random) -> str:
    """One of several styles. Only USD and GBP use a currency symbol: CAD would read as USD, and PDF core fonts have no euro sign."""
    whole = f"{amount:,}"
    k = f"{amount // 1000}" if amount % 1000 == 0 else None
    styles = ["code_post", "code_pre"]
    if currency in ("USD", "GBP"):  # no euro sign: PDF core fonts are latin-1
        styles += ["symbol", "symbol", "symbol"]
        if k:
            styles += ["symbol_k"]
    if k:
        styles += ["k_code"]
    style = rng.choice(styles)
    if style == "symbol":
        return f"{SYMBOL_FOR[currency]}{whole}"
    if style == "symbol_k":
        return f"{SYMBOL_FOR[currency]}{k}{rng.choice('kK')}"
    if style == "code_pre":
        return f"{currency} {whole}"
    if style == "code_post":
        return f"{whole} {currency}"
    return f"{k}k {currency}"


def parse_money(text: str) -> tuple[int, str]:
    m = _MONEY.match(text.strip())
    if not m:
        raise ValueError(f"unreadable amount: {text!r}")
    num = float(m["num"].replace(",", ""))
    if m["k"]:
        num *= 1000
    cur = SYMBOLS.get(m["sym"] or "") or m["pre"] or m["post"]
    if cur not in CODES:
        raise ValueError(f"unknown currency in {text!r}")
    return int(round(num)), cur


DATE_STYLES = ("iso", "us_long", "uk_long", "uk_short")
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]


def format_date(d: date, rng: random.Random, style: str | None = None) -> str:
    style = style or rng.choice(DATE_STYLES)
    month = _MONTHS[d.month - 1]
    if style == "iso":
        return d.isoformat()
    if style == "us_long":
        return f"{month} {d.day}, {d.year}"
    if style == "uk_long":
        return f"{d.day} {month} {d.year}"
    return f"{d.day} {month[:3]} {d.year}"


def parse_date(text: str) -> date:
    text = text.strip()
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unreadable date: {text!r}")
