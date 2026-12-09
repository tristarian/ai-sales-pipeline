"""Onboarding templates: TOML with a welcome email and a checklist, rendered by the same sandbox the follow-up
sequences use (``followups.templates``). No model writes any of this text.

    name = "default"
    [welcome]            subject = "...", body = "..."
    [[checklist]]        title = "...", due_days = N   (N >= 0, counted from the day the deal was won)
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from importlib import resources
from typing import Any

from ..followups.templates import _render, render_step
from . import OnboardingError


@dataclass(frozen=True)
class Item:
    title: str
    due_days: int


@dataclass(frozen=True)
class Template:
    name: str
    subject: str
    body: str
    checklist: list[Item]


@dataclass(frozen=True)
class Rendered:
    subject: str
    body: str
    items: list[Item]


def parse_template(raw: str) -> Template:
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise OnboardingError(f"onboarding template is not valid TOML: {exc}") from exc
    name = data.get("name")
    welcome = data.get("welcome")
    items = data.get("checklist")
    if not isinstance(name, str) or not name.strip():
        raise OnboardingError("onboarding template needs a name")
    if not isinstance(welcome, dict) or not str(welcome.get("subject", "")).strip() or not str(welcome.get("body", "")).strip():
        raise OnboardingError("onboarding template needs a [welcome] with a subject and a body")
    if not isinstance(items, list) or not items:
        raise OnboardingError("onboarding template needs at least one [[checklist]] item")
    out: list[Item] = []
    for i in items:
        title, days = i.get("title"), i.get("due_days")
        if not isinstance(title, str) or not title.strip():
            raise OnboardingError("every checklist item needs a title")
        if not isinstance(days, int) or isinstance(days, bool) or days < 0:
            raise OnboardingError(f"checklist item {title!r} needs due_days of zero or more")
        out.append(Item(title.strip(), days))
    return Template(name.strip(), welcome["subject"], welcome["body"], out)


def load_template(name: str) -> Template:
    if not name.replace("_", "").replace("-", "").isalnum():
        raise OnboardingError(f"unknown onboarding template {name!r}")
    path = resources.files("ai_sales_pipeline").joinpath("onboarding", "templates", f"{name}.toml")
    if not path.is_file():
        raise OnboardingError(f"unknown onboarding template {name!r}")
    t = parse_template(path.read_text(encoding="utf-8"))
    if t.name != name:
        raise OnboardingError(f"template file {name}.toml names itself {t.name!r}")
    return t


def render(t: Template, ctx: dict[str, Any]) -> Rendered:
    """Fill the welcome email and every checklist title from CRM fields. Raises FollowupError for an unknown field."""
    subject, body = render_step({"subject": t.subject, "body": t.body}, ctx)
    items = []
    for i in t.checklist:
        title = " ".join(_render(i.title, ctx).split())
        if not title:
            raise OnboardingError("a checklist title rendered empty")
        items.append(Item(title, i.due_days))
    return Rendered(subject, body, items)
