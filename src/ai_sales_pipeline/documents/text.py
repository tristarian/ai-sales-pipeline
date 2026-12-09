"""Upload to text. PDF (pypdf), DOCX (python-docx), TXT; images through Tesseract when it is installed.

Every outcome has a status; nothing is dropped silently:
ok, unsupported (type not readable, or OCR needed and Tesseract is not installed), empty, error (corrupt file).
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

IMAGE_EXTS = {"png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "webp"}
MAX_BYTES = 25 * 1024 * 1024
MAX_UNCOMPRESSED = 50 * 1024 * 1024  # DOCX: total size of the archive's members once expanded
MAX_RATIO = 100  # DOCX: expanded size over uploaded size
MAX_PAGES = 200  # PDF
MAX_TEXT_CHARS = 200_000  # extracted text kept for storing and prompting


@dataclass(frozen=True)
class TextResult:
    status: str  # ok | unsupported | empty | error
    text: str = ""
    format: str | None = None  # pdf | docx | txt | image | other
    detail: str = ""


def _ext(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    pages = PdfReader(io.BytesIO(data)).pages
    return "\n".join((pages[i].extract_text() or "") for i in range(min(len(pages), MAX_PAGES)))


def _pdf_pages(data: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


def _docx_bomb(data: bytes) -> str | None:
    """Reason to refuse a DOCX that would expand hugely, from the zip directory alone (nothing is inflated)."""
    import zipfile

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        total = sum(i.file_size for i in z.infolist())
    if total > MAX_UNCOMPRESSED or total > MAX_RATIO * max(len(data), 1):
        return (f"the DOCX would expand to {total // 1024 // 1024} MB from {len(data) // 1024} KB "
                f"(limits: {MAX_UNCOMPRESSED // 1024 // 1024} MB, ratio {MAX_RATIO}x); refused")
    return None


def _docx(data: bytes) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    lines: list[str] = []
    for item in docx.Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Paragraph):
            lines.append(item.text)
        elif isinstance(item, Table):
            for row in item.rows:
                lines.append("  ".join(cell.text for cell in row.cells))
    return "\n".join(lines)


def _ocr(data: bytes, ext: str) -> TextResult:
    if not ocr_available():
        return TextResult("unsupported", format="image",
                          detail="image upload needs OCR, and Tesseract is not installed on this server; "
                                 "install tesseract-ocr or upload a PDF, DOCX or TXT")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, f"upload.{ext}")
        with open(path, "wb") as fh:
            fh.write(data)
        try:
            proc = subprocess.run(["tesseract", path, "stdout"], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            return TextResult("error", format="image", detail=f"OCR could not run: {type(exc).__name__}: {exc}")
    if proc.returncode != 0:
        return TextResult("error", format="image", detail=f"OCR failed: {proc.stderr.strip()[:200]}")
    return TextResult("ok", proc.stdout, "image")


def read_text(filename: str, data: bytes) -> TextResult:
    ext = _ext(filename)
    if len(data) > MAX_BYTES:
        return TextResult("unsupported", format="other", detail=f"file is larger than {MAX_BYTES // 1024 // 1024} MB")
    if ext in IMAGE_EXTS:
        res = _ocr(data, ext)
        if res.status == "ok" and not res.text.strip():
            return TextResult("empty", format="image", detail="OCR found no text in the image")
        return res
    reader = {"pdf": _pdf, "docx": _docx, "txt": lambda d: d.decode("utf-8", errors="replace")}.get(ext)
    if reader is None:
        shown = f".{ext}" if ext else "(no extension)"
        return TextResult("unsupported", format="other",
                          detail=f"file type {shown} is not supported; use PDF, DOCX, TXT or an image with OCR")
    notes: list[str] = []
    try:
        if ext == "docx":
            bomb = _docx_bomb(data)
            if bomb:
                return TextResult("unsupported", format="docx", detail=bomb)
        elif ext == "pdf" and _pdf_pages(data) > MAX_PAGES:
            notes.append(f"only the first {MAX_PAGES} pages were read")
        text = reader(data)
    except Exception as exc:  # noqa: BLE001 - a corrupt file is a reported status, not a crash
        return TextResult("error", format=ext, detail=f"could not read the {ext.upper()} file: {type(exc).__name__}")
    text = text.replace("\x00", "")
    if not text.strip():
        return TextResult("empty", format=ext, detail="the file holds no text")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        notes.append(f"text truncated to {MAX_TEXT_CHARS} characters")
    return TextResult("ok", text, ext, "; ".join(notes))
