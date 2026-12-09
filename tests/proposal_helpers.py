"""Shared builders for the proposal tests: sources, model answers, a stub that answers every slot."""

from __future__ import annotations

import json

from ai_sales_pipeline.proposals.sources import Source, money

SCOPE = "a customer portal for order tracking"
DELIVERABLES = ["Portal web application", "Admin guide", "Training session"]
DM = [{"name": "Ada Probe", "title": "Director of Operations"}]
CONSTRAINTS = ["Data must stay in the EU"]


def sources(*, scope=True, dates=True, budget=True, deliverables=True, dm=True, constraints=True, value=52000) -> dict[str, Source]:
    out = {
        "deal.title": Source("deal.title", "Deal title", "Portal for Acme", "Portal for Acme"),
        "deal.client": Source("deal.client", "Client", "Acme Ltd", "Acme Ltd"),
        "deal.contact": Source("deal.contact", "Contact", "Bo Lee", "Bo Lee"),
    }
    if value:
        out["deal.value"] = Source("deal.value", "Value", {"amount": value, "currency": "USD"}, money(value, "USD"))
    if scope:
        out["facts.scope"] = Source("facts.scope", "Scope", SCOPE, SCOPE)
    if deliverables:
        out["facts.deliverables"] = Source("facts.deliverables", "Deliverables", DELIVERABLES,
                                           "\n".join(f"- {d}" for d in DELIVERABLES))
    if budget:
        out["facts.budget"] = Source("facts.budget", "Budget", {"amount": 60000, "currency": "USD"}, money(60000, "USD"))
    if dates:
        out["facts.dates.kickoff"] = Source("facts.dates.kickoff", "Kickoff", "2027-03-01", "2027-03-01")
        out["facts.dates.deadline"] = Source("facts.dates.deadline", "Deadline", "2027-06-30", "2027-06-30")
    if dm:
        out["facts.decision_makers"] = Source("facts.decision_makers", "Decision-makers", DM,
                                              "- Ada Probe, Director of Operations")
    if constraints:
        out["facts.constraints"] = Source("facts.constraints", "Constraints", CONSTRAINTS,
                                          "\n".join(f"- {c}" for c in CONSTRAINTS))
    return out


GOOD = {
    "summary": ("This project delivers " + SCOPE + ": a portal, an admin guide and a training session.",
                ["facts.scope", "facts.deliverables"]),
    "timeline": ("Work starts on 2027-03-01 and finishes by 2027-06-30.",
                 ["facts.dates.kickoff", "facts.dates.deadline"]),
    "investment": ("The proposed value is 52,000 USD.", ["deal.value"]),
    "constraints_response": ("Data must stay in the EU, and we will keep all data there.", ["facts.constraints"]),
    "stakeholders": ("Ada Probe, Director of Operations, will receive the progress updates.", ["facts.decision_makers"]),
}


def answer(overrides: dict | None = None, drop: tuple[str, ...] = ()) -> dict:
    slots = {k: {"text": t, "sources": list(s)} for k, (t, s) in GOOD.items() if k not in drop}
    for k, v in (overrides or {}).items():
        slots[k] = v
    return {"slots": slots}


def answer_json(**kw) -> str:
    return json.dumps(answer(**kw))
