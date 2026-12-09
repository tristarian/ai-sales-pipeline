from __future__ import annotations

import re

from .base import RegistryError, Workflow

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_EVENT = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


class Registry:
    def __init__(self) -> None:
        self._by_name: dict[str, Workflow] = {}

    def register(self, workflow: Workflow) -> Workflow:
        if not _NAME.match(workflow.name or ""):
            raise RegistryError(f"invalid workflow name: {workflow.name!r}")
        if not _EVENT.match(workflow.trigger.event or ""):
            raise RegistryError(f"invalid trigger event for {workflow.name}: {workflow.trigger.event!r}")
        if workflow.name in self._by_name:
            raise RegistryError(f"workflow {workflow.name!r} is already registered")
        self._by_name[workflow.name] = workflow
        return workflow

    def get(self, name: str) -> Workflow:
        try:
            return self._by_name[name]
        except KeyError:
            raise RegistryError(f"no workflow named {name!r}") from None

    def workflows_for(self, event: str) -> list[Workflow]:
        return [w for w in self._by_name.values() if w.trigger.event == event]

    def events(self) -> set[str]:
        return {w.trigger.event for w in self._by_name.values()}

    def registered(self) -> list[str]:
        """Names in the order they were registered."""
        return list(self._by_name)

    def names(self) -> list[str]:
        return sorted(self._by_name)
