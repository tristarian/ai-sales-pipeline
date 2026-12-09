"""Small HTML helpers for text that comes from the database."""

from __future__ import annotations

import re

from markupsafe import Markup, escape

from ..proposals import MARKER
from ..proposals.export import parse_blocks

_INLINE = re.compile(r"(\*\*.+?\*\*|\[\[(?:MISSING|UNVERIFIED): .*?\]\])", re.S)


def _inline(text: str) -> Markup:
    out: list[Markup] = []
    for part in _INLINE.split(text):
        if not part:
            continue
        m = MARKER.fullmatch(part)
        if m:
            cls = "m-u" if m[1] == "UNVERIFIED" else "m-m"
            out.append(Markup('<span class="{}">{}</span>').format(cls, part))
        elif part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append(Markup("<b>{}</b>").format(part[2:-2]))
        else:
            out.append(escape(part))
    return Markup("").join(out)


def proposal_html(body: str | None) -> Markup:
    """The proposal's Markdown (headings, bullets, paragraphs, bold) as HTML; flags are marked. Everything is escaped."""
    parts: list[Markup] = []
    in_list = False
    for kind, _level, text in parse_blocks(body or ""):
        if kind != "li" and in_list:
            parts.append(Markup("</ul>"))
            in_list = False
        if kind == "h":
            parts.append(Markup("<h4>{}</h4>").format(_inline(text)))
        elif kind == "li":
            if not in_list:
                parts.append(Markup("<ul>"))
                in_list = True
            parts.append(Markup("<li>{}</li>").format(_inline(text)))
        else:
            parts.append(Markup("<p>{}</p>").format(_inline(text)))
    if in_list:
        parts.append(Markup("</ul>"))
    return Markup("").join(parts)
