"""Markdown templates with slots.

A template is one Markdown file: a TOML front matter between ``+++`` lines that declares the slots, then the
Markdown body with ``{{ slot }}`` placeholders. Slot kinds:

  field     copied from one source field (``source = "facts.scope"``); no model involved
  constant  a value declared in ``[constants]`` of the template
  ai        written by the model from the source fields it ``needs`` (all must exist) and ``uses`` (optional)

The body may only contain plain ``{{ slot }}`` placeholders and no figure at all: a number can only enter the
proposal through a slot, where it is traced. A template that breaks either rule is refused when it is loaded.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from jinja2 import Environment, StrictUndefined

from . import ProposalError
from .trace import find_figures

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class TemplateError(ProposalError):
    """A template is malformed."""


@dataclass(frozen=True)
class Slot:
    name: str
    kind: str
    label: str
    source: str | None = None
    needs: tuple[str, ...] = ()
    uses: tuple[str, ...] = ()
    instruction: str = ""


@dataclass(frozen=True)
class Template:
    name: str
    title: str
    slots: dict[str, Slot]
    constants: dict[str, Any]
    body: str

    def render(self, texts: dict[str, str]) -> str:
        env = Environment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True)
        return env.from_string(self.body).render(**texts)


def parse_template(raw: str, origin: str = "template") -> Template:
    if not raw.startswith("+++\n") or "\n+++\n" not in raw[4:]:
        raise TemplateError(f"{origin}: expected a TOML front matter between +++ lines")
    front, body = raw[4:].split("\n+++\n", 1)
    try:
        meta = tomllib.loads(front)
    except tomllib.TOMLDecodeError as exc:
        raise TemplateError(f"{origin}: front matter is not valid TOML: {exc}") from exc
    name = meta.get("name", "")
    if not _NAME.match(str(name)):
        raise TemplateError(f"{origin}: invalid template name {name!r}")
    constants = dict(meta.get("constants", {}))
    slots: dict[str, Slot] = {}
    for sname, spec in (meta.get("slots") or {}).items():
        if not _NAME.match(sname):
            raise TemplateError(f"{origin}: invalid slot name {sname!r}")
        kind = spec.get("kind")
        if kind not in ("field", "constant", "ai"):
            raise TemplateError(f"{origin}: slot {sname} has unknown kind {kind!r}")
        if kind == "field" and not spec.get("source"):
            raise TemplateError(f"{origin}: field slot {sname} needs a source")
        if kind == "constant" and sname not in constants:
            raise TemplateError(f"{origin}: constant slot {sname} is not declared in [constants]")
        if kind == "ai" and not (spec.get("needs") and spec.get("instruction")):
            raise TemplateError(f"{origin}: ai slot {sname} needs 'needs' and an 'instruction'")
        slots[sname] = Slot(sname, kind, spec.get("label", sname), spec.get("source"),
                            tuple(spec.get("needs", ())), tuple(spec.get("uses", ())), spec.get("instruction", ""))
    # Only plain placeholders; anything else Jinja could do (blocks, expressions, filters) is refused.
    stripped = _PLACEHOLDER.sub("", body)
    if "{{" in stripped or "}}" in stripped or "{%" in stripped or "{#" in stripped:
        raise TemplateError(f"{origin}: only plain {{{{ slot }}}} placeholders are allowed in the body")
    used = {m[1] for m in _PLACEHOLDER.finditer(body)}
    if used != set(slots):
        raise TemplateError(f"{origin}: placeholders and declared slots differ: "
                            f"undeclared {sorted(used - set(slots))}, unused {sorted(set(slots) - used)}")
    literal = _PLACEHOLDER.sub("", body)
    figures = find_figures(literal)
    if figures:
        raise TemplateError(f"{origin}: the template text itself contains a figure ({figures[0].raw!r}); "
                            "figures may only enter through slots")
    return Template(name, str(meta.get("title", name)), slots, constants, body)


def load_template(name: str, directory: Path | None = None) -> Template:
    if not _NAME.match(name or ""):
        raise TemplateError(f"invalid template name {name!r}")
    if directory is not None:
        path = Path(directory) / f"{name}.md"
        if not path.exists():
            raise TemplateError(f"no template named {name!r} in {directory}")
        return parse_template(path.read_text(encoding="utf-8"), str(path))
    res = resources.files("ai_sales_pipeline.proposals").joinpath("templates", f"{name}.md")
    if not res.is_file():
        raise TemplateError(f"no template named {name!r}")
    return parse_template(res.read_text(encoding="utf-8"), f"{name}.md")
