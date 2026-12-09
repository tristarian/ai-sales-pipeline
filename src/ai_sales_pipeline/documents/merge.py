"""The deal-level merge across a deal's documents, and the questions for what no document answers.

Rule: for each schema field the newest document that states it wins; an older document that states a
different value is listed under ``conflicts`` (it is not silently discarded). Ties on the date are broken by
document id, so the result never depends on input order. A field that no document states is ``found: false``
and becomes a plain question for the client.
"""

from __future__ import annotations

from typing import Any

from . import FIELDS

QUESTIONS: dict[str, str] = {
    "scope": "What would you like us to build or deliver? A short description of the goal of the project would help.",
    "deliverables": "Which specific deliverables do you expect at the end, for example systems, documents or reports?",
    "budget": "What budget have you set aside for this project?",
    "dates": "When would you like the project to start, and what is the deadline?",
    "decision_makers": "Who makes the final decision on this project, and who else needs to sign off?",
    "constraints": "Are there any requirements or limits we must work within, such as compliance rules, "
                   "where data may be hosted, working hours, tools or payment terms?",
}


PARTIAL_DATE_QUESTIONS = {
    "dates.kickoff": "When would you like the project to start?",
    "dates.deadline": "What is the deadline for the project?",
}


def _merge_dates(stating: list[dict[str, Any]]) -> dict[str, Any]:
    """Per role (kickoff, deadline) the newest document wins; an older differing role value is a conflict."""
    value: dict[str, Any] = {}
    source: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []
    for role in ("kickoff", "deadline"):
        have = [e for e in stating if role in e["fields"]["dates"]["value"]]
        if not have:
            continue
        value[role] = have[0]["fields"]["dates"]["value"][role]
        source[role] = have[0]["document_id"]
        for e in have[1:]:
            if e["fields"]["dates"]["value"][role] != value[role]:
                conflicts.append({"document_id": e["document_id"], "value": {role: e["fields"]["dates"]["value"][role]}})
    first = next(e for e in stating if source and e["document_id"] in source.values())
    return {"found": True, "value": value, "source_document_id": first["document_id"],
            "citations": first["fields"]["dates"]["citations"], "conflicts": conflicts}


def partial_date_questions(merged: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """When exactly one of kickoff and deadline is known, a question about the other. None known: the general
    dates question covers it; both known: nothing."""
    d = merged["dates"]
    if not d["found"]:
        return []
    return [(f"dates.{role}", PARTIAL_DATE_QUESTIONS[f"dates.{role}"]) for role in ("kickoff", "deadline")
            if role not in d["value"]]


def merge_deal(extractions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``extractions``: one dict per document, {document_id, when, fields: {name: {value, citations}}}.
    Returns all six fields."""
    newest_first = sorted(extractions, key=lambda e: (str(e["when"]), str(e["document_id"])), reverse=True)
    merged: dict[str, dict[str, Any]] = {}
    for name in FIELDS:
        stating = [e for e in newest_first if name in e["fields"]]
        if not stating:
            merged[name] = {"found": False, "value": None, "source_document_id": None, "citations": [], "conflicts": []}
            continue
        if name == "dates" and all(isinstance(e["fields"]["dates"]["value"], dict) for e in stating):
            merged[name] = _merge_dates(stating)
            continue
        win = stating[0]
        value = win["fields"][name]["value"]
        conflicts = [{"document_id": e["document_id"], "value": e["fields"][name]["value"]}
                     for e in stating[1:] if e["fields"][name]["value"] != value]
        merged[name] = {"found": True, "value": value, "source_document_id": win["document_id"],
                        "citations": win["fields"][name]["citations"], "conflicts": conflicts}
    return merged


def missing_fields(merged: dict[str, dict[str, Any]]) -> list[str]:
    return [name for name in FIELDS if not merged[name]["found"]]
