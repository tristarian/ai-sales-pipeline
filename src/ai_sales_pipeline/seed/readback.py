"""Read text back out of a rendered document (PDF, DOCX or TXT)."""

from __future__ import annotations

from pathlib import Path


def extract_text(path: Path | str) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".txt":
        return path.read_text(encoding="utf-8")
    if suffix == ".pdf":
        from pypdf import PdfReader

        return "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
    if suffix == ".docx":
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = docx.Document(str(path))
        lines: list[str] = []
        for item in document.iter_inner_content():
            if isinstance(item, Paragraph):
                lines.append(item.text)
            elif isinstance(item, Table):
                for row in item.rows:
                    lines.append("  ".join(cell.text for cell in row.cells))
        return "\n".join(lines)
    raise ValueError(f"unsupported document type: {path.suffix}")
