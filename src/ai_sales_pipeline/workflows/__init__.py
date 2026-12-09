"""Workflow plug-ins. Register a new workflow by adding it to ``WORKFLOWS`` below."""

from __future__ import annotations

from .base import Workflow
from .registry import Registry
from .client_onboarding import client_onboarding
from .document_extraction import document_extraction
from .invoice_generation import invoice_generation
from .proposal_generation import proposal_generation
from .sample import deal_stage_followup

# The one place workflows are registered. The engine itself never changes.
WORKFLOWS: list[Workflow] = [deal_stage_followup, document_extraction, proposal_generation, invoice_generation, client_onboarding]


def default_registry() -> Registry:
    registry = Registry()
    for workflow in WORKFLOWS:
        registry.register(workflow)
    return registry
