"""Numbers describing a generated dataset (printed by the CLI, asserted by tests)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .generator import FIELDS


def summarize(ds: Any) -> dict[str, Any]:
    docs = ds.ground_truth["documents"].values()
    n = len(ds.documents)
    missing_by = {f: sum(1 for d in docs if f in d["missing"]) / n for f in FIELDS}
    facts = sum(len(d["facts"]) for d in docs)
    return {
        "organizations": len(ds.organizations),
        "contacts": len(ds.contacts),
        "deals": len(ds.deals),
        "stages": dict(Counter(d["stage"] for d in ds.deals)),
        "documents": dict(Counter(d["kind"] for d in ds.documents)),
        "formats": dict(Counter(d["format"] for d in ds.documents)),
        "facts_claimed": facts,
        "missing_field_slots": n * len(FIELDS) - facts,
        "missing_field_rate": (n * len(FIELDS) - facts) / (n * len(FIELDS)),
        "missing_rate_by_field": missing_by,
        "deals_with_withheld_fields": sum(
            1 for t in ds.ground_truth["deals"].values() if any(t[f] is None for f in FIELDS)),
        "deals_with_unrevealed_fields": sum(1 for t in ds.ground_truth["deals"].values() if t["missing"]),
        "documents_with_typos": sum(1 for d in docs if d["noise"]["typos"] > 0),
    }


def format_summary(s: dict[str, Any]) -> str:
    lines = [
        f"organizations: {s['organizations']}",
        f"contacts: {s['contacts']}",
        f"deals: {s['deals']}  by stage: " + ", ".join(f"{k}={v}" for k, v in sorted(s["stages"].items())),
        f"documents: {sum(s['documents'].values())}  by type: " + ", ".join(f"{k}={v}" for k, v in sorted(s["documents"].items())),
        "formats: " + ", ".join(f"{k}={v}" for k, v in sorted(s["formats"].items())),
        f"facts claimed: {s['facts_claimed']}",
        f"missing-field rate: {s['missing_field_rate']:.3f} ({s['missing_field_slots']} of {sum(s['documents'].values()) * len(FIELDS)} field slots)",
        "missing rate by field: " + ", ".join(f"{k}={v:.2f}" for k, v in s["missing_rate_by_field"].items()),
        f"deals with a withheld field: {s['deals_with_withheld_fields']}; with any field no document reveals: {s['deals_with_unrevealed_fields']}",
        f"documents with typos: {s['documents_with_typos']}",
    ]
    return "\n".join(lines)
