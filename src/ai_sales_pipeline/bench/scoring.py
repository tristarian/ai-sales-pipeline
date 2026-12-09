"""Pure scoring: per-field precision/recall/F1, missing-detail recall, hallucination rate.

Per document and field, against the ground truth of that document:
  predicted and equal to the truth            -> tp
  predicted and different from the truth      -> fp and fn
  predicted, truth says the field is absent   -> fp, and a hallucination
  not predicted, truth has the field          -> fn
  not predicted, truth says absent            -> correct silence
``absent`` counts every slot the truth says is absent; hallucination rate = hallucinated / absent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..documents import FIELDS


@dataclass(frozen=True)
class FieldCounts:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    absent: int = 0
    hallucinated: int = 0

    def __add__(self, o: "FieldCounts") -> "FieldCounts":
        return FieldCounts(self.tp + o.tp, self.fp + o.fp, self.fn + o.fn,
                           self.absent + o.absent, self.hallucinated + o.hallucinated)


def _n(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().strip(".,;:").lower()


def _item(s: Any) -> str:
    return re.sub(r"^(the|a|an) ", "", _n(s))


def field_matches(field: str, pred: Any, truth: Any) -> bool:
    if field == "scope":
        return _item(pred) == _item(truth)  # a leading article is not a difference
    if field == "budget":
        return int(pred["amount"]) == int(truth["amount"]) and str(pred["currency"]).upper() == str(truth["currency"]).upper()
    if field in ("deliverables", "constraints"):
        return {_item(x) for x in pred} == {_item(x) for x in truth}
    if field == "dates":
        return {k: v for k, v in pred.items() if v} == {k: v for k, v in truth.items() if v}
    if field == "decision_makers":
        return ({(_n(p["name"]), _n(p.get("title") or "")) for p in pred}
                == {(_n(p["name"]), _n(p.get("title") or "")) for p in truth})
    raise ValueError(f"unknown field {field!r}")


def doc_counts(predicted: dict[str, Any], truth: dict[str, Any], fields=FIELDS) -> dict[str, FieldCounts]:
    out: dict[str, FieldCounts] = {}
    for f in fields:
        has_truth, has_pred = f in truth, f in predicted
        if has_pred and has_truth:
            ok = field_matches(f, predicted[f], truth[f]["value"])
            out[f] = FieldCounts(tp=1) if ok else FieldCounts(fp=1, fn=1)
        elif has_pred:
            out[f] = FieldCounts(fp=1, absent=1, hallucinated=1)
        elif has_truth:
            out[f] = FieldCounts(fn=1)
        else:
            out[f] = FieldCounts(absent=1)
    return out


def _prf(c: FieldCounts) -> dict[str, Any]:
    p = c.tp / (c.tp + c.fp) if c.tp + c.fp else None
    r = c.tp / (c.tp + c.fn) if c.tp + c.fn else None
    f1 = 2 * p * r / (p + r) if p is not None and r is not None and p + r else (0.0 if p is not None and r is not None else None)
    return {"precision": p, "recall": r, "f1": f1, "tp": c.tp, "fp": c.fp, "fn": c.fn,
            "absent": c.absent, "hallucinated": c.hallucinated}


def summarize(per_doc: list[dict[str, FieldCounts]]) -> dict[str, dict[str, Any]]:
    totals: dict[str, FieldCounts] = {}
    for d in per_doc:
        for f, c in d.items():
            totals[f] = totals.get(f, FieldCounts()) + c
    out = {f: _prf(c) for f, c in totals.items()}
    micro = FieldCounts()
    for c in totals.values():
        micro = micro + c
    out["_all"] = {**_prf(micro), "hallucination_rate": (micro.hallucinated / micro.absent) if micro.absent else None}
    for f, c in totals.items():
        out[f]["hallucination_rate"] = (c.hallucinated / c.absent) if c.absent else None
    return out


def missing_detail_scores(deals: dict[str, dict[str, list[str]]]) -> dict[str, Any]:
    """deals: {deal: {"truly_missing": [...], "asked": [...]}}."""
    miss = asked = hit = 0
    for d in deals.values():
        tm, ak = set(d["truly_missing"]), set(d["asked"])
        miss += len(tm)
        asked += len(ak)
        hit += len(tm & ak)
    return {"recall": hit / miss if miss else None, "question_precision": hit / asked if asked else None,
            "missing_total": miss, "asked_total": asked, "hits": hit, "deals": len(deals)}
