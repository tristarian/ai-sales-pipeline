"""Proposal generation: Markdown templates with slots, filled only from verified fields, every figure traced."""

from __future__ import annotations

import re

MARKER = re.compile(r"\[\[(MISSING|UNVERIFIED): (.*?)\]\]", re.S)


class ProposalError(RuntimeError):
    """A proposal operation was refused (wrong status, flags open, not approved, unknown template, ...)."""
