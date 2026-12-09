"""The workflow plug-in shape: trigger -> reads -> AI step -> review -> output."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import psycopg


class RegistryError(ValueError):
    """A workflow definition was refused by the registry."""


@dataclass(frozen=True)
class Trigger:
    """The event that starts the workflow and the payload fields it requires."""

    event: str
    required: Mapping[str, type] = field(default_factory=dict)


@dataclass(frozen=True)
class AIStep:
    """One call through the model wrapper. ``parse`` turns the raw text into the step result."""

    system: str
    build_prompt: Callable[[dict[str, Any]], str]
    parse: Callable[[str], Any] = str.strip


@dataclass(frozen=True)
class Decision:
    status: str  # approved | needs_human | rejected
    reason: str = ""


def approve() -> Decision:
    return Decision("approved")


def needs_human(reason: str) -> Decision:
    return Decision("needs_human", reason)


def reject(reason: str) -> Decision:
    return Decision("rejected", reason)


@dataclass
class RunContext:
    run_id: Any
    payload: dict[str, Any]
    reads: dict[str, Any] = field(default_factory=dict)
    ai: Any = None


@dataclass(frozen=True)
class Workflow:
    """A pluggable workflow. Add one by writing a module and registering it in one place."""

    name: str
    trigger: Trigger
    reads: Callable[[psycopg.Connection, dict[str, Any]], dict[str, Any]]
    ai_step: AIStep | None
    review: Callable[[RunContext], Decision]
    output: Callable[[psycopg.Connection, RunContext], dict[str, Any]]
    description: str = ""
    trigger_label: str = ""  # plain words for the admin screen; the event name is shown when empty
