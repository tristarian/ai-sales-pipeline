"""Invoices: drafted from a won deal and the accepted proposal's line items, every figure traced to a source (the
P3 trace code), reviewed by a person, exported to PDF and sent only after approval."""

from __future__ import annotations

PAYMENT_TERMS_DAYS = 30


class BillingError(RuntimeError):
    """An invoice operation was refused (wrong status, flags open, no recipient, nothing to invoice, ...)."""


class NotApproved(BillingError):
    """The invoice is not approved: it cannot be exported or sent."""
