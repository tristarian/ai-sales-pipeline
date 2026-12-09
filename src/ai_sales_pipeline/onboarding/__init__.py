"""Client onboarding: a checklist of tasks and a welcome email, both from a template, created when a deal is won."""

from __future__ import annotations


class OnboardingError(RuntimeError):
    """An onboarding template or operation was refused."""
