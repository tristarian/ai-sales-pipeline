"""Follow-ups: sequences (day 0 / 3 / 7 style) sent through SMTP, stopped by a reply or a stage change; tasks and
reminders; meetings read from a calendar feed.

Nothing here writes copy with a model: email bodies are templates filled from CRM fields, and a person approves each
step before it can be sent (the database refuses a send without that approval).
"""

from __future__ import annotations


class FollowupError(RuntimeError):
    """A follow-up operation was refused (no email address, closed deal, not approved, bad template, ...)."""
