"""The bench's scoring is pure: per-field P/R/F1, missing-detail recall, hallucination rate."""

from __future__ import annotations

import pytest

from ai_sales_pipeline.bench.scoring import (
    FieldCounts, doc_counts, field_matches, missing_detail_scores, summarize,
)

TRUTH = {
    "scope": {"value": "a gap analysis"},
    "budget": {"value": {"amount": 52000, "currency": "GBP"}},
    "deliverables": {"value": ["policy pack", "The roadmap"]},
    "dates": {"value": {"deadline": "2027-12-18"}},
    "decision_makers": {"value": [{"name": "Quinn Lindqvist", "title": "Head of IT"}]},
}


def test_matching_rules():
    assert field_matches("scope", "A gap analysis.", "a gap analysis")
    assert field_matches("scope", "gap analysis", "a gap analysis")
    assert not field_matches("scope", "other", "a gap analysis")
    assert field_matches("budget", {"amount": 52000, "currency": "GBP"}, {"amount": 52000, "currency": "GBP"})
    assert not field_matches("budget", {"amount": 52000, "currency": "USD"}, {"amount": 52000, "currency": "GBP"})
    assert field_matches("deliverables", ["roadmap", "Policy Pack"], ["policy pack", "The roadmap"])
    assert not field_matches("deliverables", ["roadmap"], ["policy pack", "The roadmap"])
    assert field_matches("dates", {"deadline": "2027-12-18"}, {"deadline": "2027-12-18"})
    assert not field_matches("dates", {"deadline": "2027-12-18", "kickoff": "2027-01-01"}, {"deadline": "2027-12-18"})
    assert field_matches("decision_makers", [{"name": "quinn lindqvist", "title": "head of it"}], [{"name": "Quinn Lindqvist", "title": "Head of IT"}])


def test_counts_tp_fp_fn_and_hallucination():
    predicted = {
        "scope": "a gap analysis",                                   # tp
        "budget": {"amount": 1, "currency": "GBP"},                  # wrong value: fp + fn
        "constraints": ["no downtime"],                              # truth absent: fp + hallucination
    }
    c = doc_counts(predicted, TRUTH, fields=["scope", "budget", "deliverables", "dates", "decision_makers", "constraints"])
    assert c["scope"] == FieldCounts(tp=1)
    assert c["budget"] == FieldCounts(fp=1, fn=1)
    assert c["deliverables"] == FieldCounts(fn=1)
    assert c["constraints"] == FieldCounts(fp=1, hallucinated=1, absent=1)
    assert c["dates"] == FieldCounts(fn=1)


def test_summary_precision_recall_f1_and_hallucination_rate():
    a = {"scope": FieldCounts(tp=3, fp=1, fn=0, absent=2, hallucinated=1)}
    b = {"scope": FieldCounts(tp=1, fp=0, fn=3, absent=2, hallucinated=0)}
    s = summarize([a, b])
    assert s["scope"]["precision"] == pytest.approx(4 / 5)
    assert s["scope"]["recall"] == pytest.approx(4 / 7)
    assert s["scope"]["f1"] == pytest.approx(2 * (4 / 5) * (4 / 7) / (4 / 5 + 4 / 7))
    assert s["_all"]["hallucination_rate"] == pytest.approx(1 / 4)
    assert summarize([{"scope": FieldCounts()}])["scope"]["precision"] is None


def test_missing_detail_recall_and_question_precision():
    deals = {
        "D1": {"truly_missing": ["budget", "dates"], "asked": ["budget", "dates", "scope"]},
        "D2": {"truly_missing": ["constraints"], "asked": []},
        "D3": {"truly_missing": [], "asked": []},
    }
    r = missing_detail_scores(deals)
    assert r["recall"] == pytest.approx(2 / 3)       # 2 of 3 truly missing fields were asked about
    assert r["question_precision"] == pytest.approx(2 / 3)  # 2 of 3 questions were for truly missing fields
    assert r["missing_total"] == 3 and r["asked_total"] == 3
