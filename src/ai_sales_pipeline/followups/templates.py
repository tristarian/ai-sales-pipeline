"""Email templates for sequences. Plain text with ``{{ field }}`` placeholders, rendered in a sandbox.

A template that names a field that does not exist is refused (it is never rendered as an empty string), and the
rendered subject may not contain a line break (header injection). The available fields are listed in ``FIELDS``.
No model writes any of this text.
"""

from __future__ import annotations

from typing import Any

from jinja2 import StrictUndefined
from jinja2.exceptions import SecurityError, TemplateError, UndefinedError
from jinja2.sandbox import SandboxedEnvironment

from . import FollowupError

FIELDS = {
    "contact": ("full_name", "first_name", "email"),
    "organization": ("name",),
    "deal": ("title",),
    "sender": "the person who started the sequence",
}

DEFAULT_SEQUENCE: list[dict[str, Any]] = [
    {"day": 0,
     "subject": "Following up on {{ deal.title }}",
     "body": "Hi {{ contact.first_name }},\n\nThank you for your time on {{ deal.title }}. I wanted to make sure you have "
             "everything you need from us at {{ organization.name }}'s end to take the next step.\n\n"
             "Is there anything I can clarify?\n\nBest regards,\n{{ sender }}\n"},
    {"day": 3,
     "subject": "Re: Following up on {{ deal.title }}",
     "body": "Hi {{ contact.first_name }},\n\nA short reminder about {{ deal.title }}. If another time suits you better "
             "for a call, just say so and I will adjust.\n\nBest regards,\n{{ sender }}\n"},
    {"day": 7,
     "subject": "Re: Following up on {{ deal.title }}",
     "body": "Hi {{ contact.first_name }},\n\nI do not want to crowd your inbox, so this is my last note on "
             "{{ deal.title }}. If the timing is not right, tell me and I will check back later.\n\n"
             "Best regards,\n{{ sender }}\n"},
]

_env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True)


def _render(text: str, ctx: dict[str, Any]) -> str:
    try:
        return _env.from_string(text).render(**ctx)
    except UndefinedError as exc:
        raise FollowupError(f"template names an unknown field: {exc.message}") from exc
    except (SecurityError, TemplateError) as exc:
        raise FollowupError(f"template refused: {exc}") from exc


def render_step(step: dict[str, Any], ctx: dict[str, Any]) -> tuple[str, str]:
    """Render one step template to ``(subject, body)``."""
    subject = _render(step["subject"], ctx).strip()
    body = _render(step["body"], ctx)
    if "\n" in subject or "\r" in subject:
        raise FollowupError("the subject contains a line break")
    if not subject or not body.strip():
        raise FollowupError("the rendered email is empty")
    return subject, body
