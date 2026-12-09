"""A document as the model sees it: numbered lines, every character of document text escaped.

Document text is untrusted. Escaping makes it impossible to close a ``<line>`` or ``<doc>`` tag or to forge a
new one; lines that look like instructions to the model are flagged, and a fact that cites only such lines is
dropped by ``verify``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

_DELIMITER = re.compile(r"<\s*/?\s*(line|doc)\b", re.I)
_INSTRUCTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|earlier|system|preceding)\b"
    r"|\b(system|developer|assistant)\s*(prompt|message|:)"
    r"|\byou\s+are\s+now\b|\bnew\s+instructions?\b|\bact\s+as\s+(an?\s+)?(admin|root|system)\b"
    r"|\bdo\s+not\s+follow\b.{0,40}\binstructions?\b",
    re.I,
)


@dataclass(frozen=True)
class Line:
    no: int  # 1-based, over non-empty lines
    text: str

    @property
    def suspicious(self) -> bool:
        """The line holds the prompt's own delimiter or reads like an instruction to the model."""
        return bool(_DELIMITER.search(self.text) or _INSTRUCTION.search(self.text))


def split_lines(text: str) -> list[Line]:
    out: list[Line] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = " ".join(raw.split())
        if stripped:
            out.append(Line(len(out) + 1, stripped))
    return out


def _esc(s: str) -> str:
    return html.escape(s, quote=True)


def render_document(lines: list[Line], title: str = "") -> str:
    parts = [f'<doc title="{_esc(title)}">']
    for ln in lines:
        parts.append(f'<line n="{ln.no}">{_esc(ln.text)}</line>')
    parts.append("</doc>")
    return "\n".join(parts)
