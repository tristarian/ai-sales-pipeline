"""Write the dataset: documents as PDF / DOCX / TXT, plus dataset.json and ground_truth.json.

Documents are lists of blocks: ("h", text) heading, ("p", text) paragraph, ("li", text) list item,
("kv", [(key, value), ...]) a key/value table. The ground truth goes to its own file and never into
dataset.json.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

FIXED_STAMP = datetime(2026, 12, 1, 9, 0, 0)


def blocks_to_text(blocks: list[tuple[str, Any]]) -> str:
    out: list[str] = []
    for kind, value in blocks:
        if kind == "li":
            out.append(f"- {value}")
        elif kind == "kv":
            out.extend(f"{k}: {v}" for k, v in value)
            out.append("")
        elif kind == "raw":
            out.append(value)
            out.append("")
        else:
            out.append(str(value))
            out.append("")
    return "\n".join(out).strip() + "\n"


def _render_txt(path: Path, doc: dict[str, Any]) -> None:
    path.write_text(doc["text"], encoding="utf-8")


def _render_docx(path: Path, doc: dict[str, Any]) -> None:
    import docx

    d = docx.Document()
    d.core_properties.created = FIXED_STAMP
    d.core_properties.modified = FIXED_STAMP
    d.core_properties.author = doc["author"]
    d.core_properties.title = doc["title"]
    for kind, value in doc["blocks"]:
        if kind == "h":
            d.add_heading(value, level=2 if doc["style"].endswith("table") else 1)
        elif kind == "li":
            d.add_paragraph(value, style="List Bullet")
        elif kind == "kv":
            t = d.add_table(rows=0, cols=2)
            t.style = "Table Grid"
            for k, v in value:
                row = t.add_row().cells
                row[0].text, row[1].text = k, v
        else:
            for line in str(value).split("\n"):
                d.add_paragraph(line)
    d.save(str(path))


def _render_pdf(path: Path, doc: dict[str, Any]) -> None:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_creation_date(FIXED_STAMP)
    pdf.set_title(doc["title"])
    pdf.set_author(doc["author"])
    pdf.set_margins(20, 18, 20)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    family = "Courier" if doc["kind"] == "email" and "terse" in doc["style"] else "Helvetica"

    def line(text: str, size: int = 11, style: str = "", h: float = 6) -> None:
        pdf.set_font(family, style, size)
        pdf.multi_cell(0, h, text, new_x="LMARGIN", new_y="NEXT")

    for kind, value in doc["blocks"]:
        if kind == "h":
            pdf.ln(2)
            line(value, 14, "B", 8)
        elif kind == "li":
            line(f"- {value}")
        elif kind == "kv":
            for k, v in value:
                line(f"{k}: {v}")
            pdf.ln(2)
        else:
            for part in str(value).split("\n"):
                line(part)
            pdf.ln(1.5)
    pdf.output(str(path))


RENDERERS = {"txt": _render_txt, "docx": _render_docx, "pdf": _render_pdf}


def write_dataset(ds: Any, out: Path | str) -> Path:
    out = Path(out)
    (out / "documents").mkdir(parents=True, exist_ok=True)
    for doc in ds.documents:
        RENDERERS[doc["format"]](out / doc["filename"], doc)
    world = {
        "seed": ds.seed,
        "organizations": ds.organizations,
        "contacts": ds.contacts,
        "deals": ds.deals,
        "documents": [{k: d[k] for k in ("id", "deal_id", "organization_id", "kind", "format", "title", "filename")}
                      for d in ds.documents],
    }
    (out / "dataset.json").write_text(json.dumps(world, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "ground_truth.json").write_text(json.dumps(ds.ground_truth, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out
