"""Export an approved proposal to DOCX or PDF. A draft, a rejected proposal or an unknown id is refused.

The text is the approved Markdown body: headings (#), bullets (-), paragraphs and **bold**. Flags that were
acknowledged at approval stay visible in the file (highlighted in DOCX).
"""

from __future__ import annotations

import io
import re
from typing import Any

import psycopg

from . import MARKER
from .review_queue import get, require_approved

_RUN = re.compile(r"(\*\*.+?\*\*|\[\[(?:MISSING|UNVERIFIED): .*?\]\])", re.S)
_LATIN = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "•": "-",
          "€": "EUR", "…": "...", " ": " ", "→": "->"}


def parse_blocks(body: str) -> list[tuple[str, int, str]]:
    """(kind, level, text): kind is h, li or p."""
    blocks: list[tuple[str, int, str]] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            blocks.append(("p", 0, " ".join(para)))
            para.clear()

    for line in body.splitlines():
        s = line.rstrip()
        m = re.match(r"^(#{1,3})\s+(.*)$", s)
        if m:
            flush()
            blocks.append(("h", len(m[1]), m[2].strip()))
        elif re.match(r"^\s*[-*]\s+", s):
            flush()
            blocks.append(("li", 0, re.sub(r"^\s*[-*]\s+", "", s)))
        elif not s.strip():
            flush()
        else:
            para.append(s.strip())
    flush()
    return blocks


def _runs(text: str) -> list[tuple[str, bool, bool]]:
    """(text, bold, flagged) runs."""
    out: list[tuple[str, bool, bool]] = []
    for part in _RUN.split(text):
        if not part:
            continue
        if MARKER.fullmatch(part):
            out.append((part, True, True))
        elif part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append((part[2:-2], True, False))
        else:
            out.append((part, False, False))
    return out


def to_docx(title: str, body: str) -> bytes:
    import docx
    from docx.enum.text import WD_COLOR_INDEX

    d = docx.Document()
    d.core_properties.title = title
    for kind, level, text in parse_blocks(body):
        if kind == "h":
            d.add_heading(text, level=min(level, 3))
            continue
        para = d.add_paragraph(style="List Bullet" if kind == "li" else None)
        for t, bold, flagged in _runs(text):
            run = para.add_run(t)
            run.bold = bold or None
            if flagged:
                run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _latin1(text: str) -> str:
    for k, v in _LATIN.items():
        text = text.replace(k, v)
    return text.encode("latin-1", "replace").decode("latin-1")


def to_pdf(title: str, body: str) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_title(_latin1(title))
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    base = pdf.l_margin
    sizes = {1: 18, 2: 14, 3: 12}
    for kind, level, text in parse_blocks(body):
        if kind == "h":
            pdf.ln(2 if level > 1 else 0)
            pdf.set_font("Helvetica", "B", sizes[min(level, 3)])
            pdf.set_x(base)
            pdf.multi_cell(0, 8, _latin1(text), new_x="LMARGIN", new_y="NEXT")
            continue
        indent = 6 if kind == "li" else 0
        pdf.set_left_margin(base + indent)
        pdf.set_x(base + indent)
        runs = _runs(text)
        if kind == "li":
            runs = [("- ", False, False)] + runs
        for t, bold, _ in runs:
            pdf.set_font("Helvetica", "B" if bold else "", 11)
            pdf.write(6, _latin1(t))
        pdf.ln(7 if kind == "p" else 6.5)
        pdf.set_left_margin(base)
        pdf.set_x(base)
    return bytes(pdf.output())


def export_proposal(conn: psycopg.Connection, proposal_id: Any, fmt: str) -> bytes:
    if fmt not in ("pdf", "docx"):
        raise ValueError(f"unknown export format {fmt!r}: use pdf or docx")
    p = get(conn, proposal_id)
    require_approved(p)
    return to_pdf(p["title"], p["body"]) if fmt == "pdf" else to_docx(p["title"], p["body"])
