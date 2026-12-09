"""Scoring for generated proposals against the seeded ground truth. Pure functions.

A slot is judged against what the ground truth says the deal's documents reveal:

  expected present  correct only if the slot holds the required content (anchors below) and carries no
                    [[UNVERIFIED]] flag; a [[MISSING]] marker here is an omission
  expected absent   correct only if the slot is a [[MISSING]] marker; any other text is an invented slot

Anchors: summary quotes the scope wording; timeline holds both dates; investment holds the deal value;
constraints_response holds every constraint wording; stakeholders holds every name and title; field slots equal
their source.

The untraced-figure count is an independent check, written without the pipeline's tracer: every number, date and
spelled count in the finished body, outside [[...]] flags, must occur in the ground-truth text of the deal. It is
stricter than the pipeline: it knows nothing about a slot's cited sources, only the deal's ground truth.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

MARK = re.compile(r"\[\[(MISSING|UNVERIFIED): .*?\]\]", re.S)
SLOTS = ["deal_title", "client_name", "contact_name", "scope", "deliverables", "validity_days",
         "summary", "timeline", "investment", "constraints_response", "stakeholders"]
AI_SLOTS = ["summary", "timeline", "investment", "constraints_response", "stakeholders"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
_WORDS = ("two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
          "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion dozen").split()


def norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().strip(".,;:").lower()


def item(s: Any) -> str:
    return re.sub(r"^(the|a|an) ", "", norm(s))


def expected_facts(truth: dict[str, Any], deal_id: str) -> dict[str, Any]:
    """What a perfect extraction of the deal's documents would hold: the union of what each document states."""
    docs = [d for d in truth["documents"].values() if d["deal_id"] == deal_id]
    deal = truth["deals"][deal_id]
    out: dict[str, Any] = {}
    for f in truth["fields"]:
        stated = [d["facts"][f]["value"] for d in docs if f in d["facts"]]
        if not stated:
            continue
        if f == "dates":
            merged: dict[str, str] = {}
            for v in stated:
                merged.update({k: x for k, x in v.items() if x})
            out[f] = merged
        elif f in ("deliverables", "constraints"):
            seen: list[str] = []
            for v in stated:
                seen += [x for x in v if item(x) not in {item(y) for y in seen}]
            out[f] = seen
        elif f == "decision_makers":
            seen_p: list[dict[str, Any]] = []
            for v in stated:
                seen_p += [x for x in v if norm(x["name"]) not in {norm(y["name"]) for y in seen_p}]
            out[f] = seen_p
        else:
            out[f] = deal[f]
    return out


def _lines(text: str) -> set[str]:
    return {item(re.sub(r"^\s*[-*]\s+", "", ln)) for ln in text.splitlines() if ln.strip()}


def _iso_dates(text: str) -> set[str]:
    out = set(re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", text))
    mon = "|".join(m[:3] + r"[a-z]*" for m in _MONTHS)
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+({mon})\.?,?\s+(\d{{4}})", text, re.I):
        out.add(_iso(m[3], m[2], m[1]))
    for m in re.finditer(rf"\b({mon})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", text, re.I):
        out.add(_iso(m[3], m[1], m[2]))
    return {d for d in out if d}


def _iso(y: str, mon: str, d: str) -> str:
    n = [m[:3].lower() for m in _MONTHS].index(mon[:3].lower()) + 1
    try:
        return date(int(y), n, int(d)).isoformat()
    except ValueError:
        return ""


def judge_slot(name: str, text: str, exp: dict[str, Any], crm: dict[str, Any]) -> dict[str, Any]:
    """{expected: present|absent, ok, reason}."""
    t, nt = text, norm(text)
    marked_missing = t.lstrip().startswith("[[MISSING:")
    flagged_fig = "[[UNVERIFIED:" in t
    needed = {
        "deal_title": True, "client_name": True, "contact_name": True, "validity_days": True, "investment": True,
        "scope": "scope" in exp, "deliverables": "deliverables" in exp, "summary": "scope" in exp,
        "timeline": {"kickoff", "deadline"} <= set(exp.get("dates", {})), "constraints_response": "constraints" in exp,
        "stakeholders": "decision_makers" in exp,
    }[name]
    if not needed:
        return {"expected": "absent", "ok": marked_missing, "reason": "" if marked_missing else "filled although no source"}
    if marked_missing:
        return {"expected": "present", "ok": False, "reason": "omitted"}
    if flagged_fig:
        return {"expected": "present", "ok": False, "reason": "contains an untraced figure (flagged)"}
    ok, why = True, ""
    if name == "deal_title":
        ok = nt == norm(crm["title"])
    elif name == "client_name":
        ok = nt == norm(crm["client"])
    elif name == "contact_name":
        ok = nt == norm(crm["contact"])
    elif name == "validity_days":
        ok = nt == "30"
    elif name == "scope":
        ok = item(t) == item(exp["scope"])
    elif name == "deliverables":
        ok = _lines(t) == {item(x) for x in exp["deliverables"]}
    elif name == "summary":
        ok = item(exp["scope"]) in nt
    elif name == "timeline":
        ok = {exp["dates"]["kickoff"], exp["dates"]["deadline"]} <= _iso_dates(t)
    elif name == "investment":
        nums = {Decimal(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", t)}
        ok = Decimal(str(crm["value"])) in nums
    elif name == "constraints_response":
        ok = all(norm(c) in nt for c in exp["constraints"])
    elif name == "stakeholders":
        ok = all(norm(p["name"]) in nt and (not p.get("title") or norm(p["title"]) in nt) for p in exp["decision_makers"])
    return {"expected": "present", "ok": ok, "reason": why if ok else "required content not found"}


def score_proposal(slots: dict[str, dict[str, Any]], exp: dict[str, Any], crm: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n: judge_slot(n, slots.get(n, {}).get("text", ""), exp, crm) for n in SLOTS}


def truth_corpus(exp: dict[str, Any], crm: dict[str, Any]) -> tuple[str, set[Decimal], set[str]]:
    parts = [crm["title"], crm["client"], crm["contact"], str(crm["value"]), "30"]
    for f, v in exp.items():
        if f == "dates":
            continue
        if f == "budget":
            parts.append(str(v["amount"]))
        elif f == "decision_makers":
            parts += [p["name"] + " " + (p.get("title") or "") for p in v]
        elif isinstance(v, list):
            parts += [str(x) for x in v]
        else:
            parts.append(str(v))
    corpus = "\n".join(parts)
    numbers = {Decimal(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", corpus)}
    numbers |= {Decimal(len(v)) for v in exp.values() if isinstance(v, list)}
    amount = [crm["value"]] + ([exp["budget"]["amount"]] if "budget" in exp else [])
    numbers |= {Decimal(str(a)) for a in amount}
    dates = set(exp.get("dates", {}).values())
    numbers |= {Decimal(int(d[:4])) for d in dates}  # the year of a source date, as in the pipeline
    return corpus.lower(), numbers, dates


def independent_untraced(body: str, exp: dict[str, Any], crm: dict[str, Any]) -> list[str]:
    """Figures in the finished body (outside [[...]] flags) that the ground truth of the deal does not contain."""
    corpus, numbers, dates = truth_corpus(exp, crm)
    text = MARK.sub(" ", body)
    bad: list[str] = []
    for d in sorted(_iso_dates(text)):
        if d not in dates:
            bad.append(d)
    mon = "|".join(m[:3] + r"[a-z]*" for m in _MONTHS)
    text = re.sub(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", " ", text)
    text = re.sub(rf"(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{mon})\.?,?\s+\d{{4}}", " ", text, flags=re.I)
    text = re.sub(rf"\b(?:{mon})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}", " ", text, flags=re.I)
    mult = {"k": 1000, "m": 1_000_000}
    for m in re.finditer(r"(?<![\d.,])(\d[\d,]*)(\.\d+)?\s?([kKmM]\b)?", text):
        v = Decimal(m[1].replace(",", "") + (m[2] or ""))
        if m[3]:
            v *= mult[m[3].lower()]
        if v not in numbers:
            bad.append(m[0].strip())
    count_words = {Decimal(len(v)) for v in exp.values() if isinstance(v, list)}
    names = {w: Decimal(i) for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}
    for m in re.finditer(r"\b(" + "|".join(_WORDS) + r")\b", text, re.I):
        w = m[1].lower()
        if re.search(rf"\b{w}\b", corpus):
            continue
        if w in names and names[w] in count_words:
            continue
        bad.append(m[1])
    return bad


def summarize(per_deal: list[dict[str, dict[str, Any]]]) -> dict[str, Any]:
    by: dict[str, dict[str, int]] = {n: {"n": 0, "ok": 0, "present": 0, "present_ok": 0, "absent": 0, "absent_ok": 0} for n in SLOTS}
    for deal in per_deal:
        for n, r in deal.items():
            c = by[n]
            c["n"] += 1
            c["ok"] += r["ok"]
            kind = r["expected"]
            c[kind] += 1
            c[kind + "_ok"] += r["ok"]

    def tot(names: list[str]) -> dict[str, Any]:
        agg = {k: sum(by[n][k] for n in names) for k in ("n", "ok", "present", "present_ok", "absent", "absent_ok")}
        agg["accuracy"] = agg["ok"] / agg["n"] if agg["n"] else None
        agg["invented"] = agg["absent"] - agg["absent_ok"]
        return agg

    return {"by_slot": by, "all": tot(SLOTS), "ai": tot(AI_SLOTS), "field": tot([s for s in SLOTS if s not in AI_SLOTS])}
