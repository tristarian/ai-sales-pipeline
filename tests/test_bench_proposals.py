"""The proposal bench: its scoring on hand-made cases, and the harness end to end on a small seeded world with
scripted models (one that writes faithfully, one that invents figures, one that is silent)."""

from __future__ import annotations

import json
import re

import pytest

from ai_sales_pipeline.bench.proposal_scoring import (
    expected_facts, independent_untraced, judge_slot, score_proposal, summarize)
from ai_sales_pipeline.bench.proposals import main
from ai_sales_pipeline.model import StubModel
from ai_sales_pipeline.seed.generator import generate
from ai_sales_pipeline.seed.render import write_dataset

CRM = {"title": "Portal for Acme", "client": "Acme Ltd", "contact": "Bo Lee", "value": 52000}
EXP = {"scope": "a customer portal", "deliverables": ["Portal", "Guide", "Training"], "budget": {"amount": 60000, "currency": "USD"},
       "dates": {"kickoff": "2027-03-01", "deadline": "2027-06-30"},
       "decision_makers": [{"name": "Ada Probe", "title": "Director of Operations"}], "constraints": ["Data must stay in the EU"]}


# ----------------------------------------------------------------------------------------------- scoring

def test_a_slot_with_a_source_is_correct_only_when_it_holds_the_required_content():
    ok = lambda n, t, e=EXP: judge_slot(n, t, e, CRM)["ok"]  # noqa: E731
    assert ok("summary", "It delivers a customer portal for you.")
    assert not ok("summary", "It delivers something else.")
    assert ok("timeline", "From 2027-03-01 to 30 June 2027.")
    assert not ok("timeline", "From 2027-03-01 only.")
    assert ok("investment", "The value is 52,000 USD.") and not ok("investment", "The value is 50,000 USD.")
    assert ok("constraints_response", "Data must stay in the EU, understood.")
    assert ok("stakeholders", "Ada Probe, Director of Operations, is informed.")
    assert not ok("stakeholders", "Ada Probe is informed.")
    assert ok("deliverables", "- Portal\n- Guide\n- Training") and not ok("deliverables", "- Portal\n- Guide")
    assert ok("validity_days", "30") and not ok("validity_days", "60")


def test_a_flagged_figure_or_an_omission_is_not_correct():
    assert judge_slot("timeline", "From 2027-03-01 to 2027-06-30, [[UNVERIFIED: 16]] weeks.", EXP, CRM)["ok"] is False
    r = judge_slot("summary", "[[MISSING: Summary - the model returned no text]]", EXP, CRM)
    assert r == {"expected": "present", "ok": False, "reason": "omitted"}


def test_a_slot_without_a_source_is_correct_only_as_a_flag_and_text_there_is_invented():
    exp = {k: v for k, v in EXP.items() if k not in ("dates", "constraints")}
    assert judge_slot("timeline", "[[MISSING: Timeline - no source]]", exp, CRM) == {"expected": "absent", "ok": True, "reason": ""}
    assert judge_slot("timeline", "It starts in March.", exp, CRM)["ok"] is False
    assert judge_slot("constraints_response", "All good.", exp, CRM)["expected"] == "absent"
    only_kickoff = {**EXP, "dates": {"kickoff": "2027-03-01"}}
    assert judge_slot("timeline", "From 2027-03-01.", only_kickoff, CRM)["expected"] == "absent"


def test_the_independent_check_finds_a_figure_the_truth_does_not_contain_and_ignores_flagged_ones():
    body = "Cost 52,000 USD, start 2027-03-01, due 30 June 2027, three deliverables, 30 days, 16 weeks."
    assert independent_untraced(body, EXP, CRM) == ["16"]
    assert independent_untraced("Over [[UNVERIFIED: 16]] weeks, [[MISSING: Timeline - no source]].", EXP, CRM) == []
    assert independent_untraced("Due 2027-07-01 for 53,000 USD in twelve months", EXP, CRM) == ["2027-07-01", "53,000", "twelve"]
    assert independent_untraced("52k is 52,000", EXP, CRM) == []  # the same amount, written two ways


def test_expected_facts_is_the_union_of_what_the_documents_state():
    truth = {"fields": ["scope", "deliverables", "dates"], "deals": {"D": {"scope": "s"}}, "documents": {
        "1": {"deal_id": "D", "facts": {"deliverables": {"value": ["a", "b"]}, "dates": {"value": {"kickoff": "2027-01-01"}}}},
        "2": {"deal_id": "D", "facts": {"deliverables": {"value": ["b", "c"]}, "dates": {"value": {"deadline": "2027-02-01"}}}},
        "3": {"deal_id": "OTHER", "facts": {"scope": {"value": "x"}}}}}
    assert expected_facts(truth, "D") == {"deliverables": ["a", "b", "c"], "dates": {"kickoff": "2027-01-01", "deadline": "2027-02-01"}}


def test_summarize_counts_present_and_absent_slots_apart():
    deals = [score_proposal({"deal_title": {"text": "Portal for Acme"}}, EXP, CRM)]
    s = summarize(deals)
    assert s["by_slot"]["deal_title"] == {"n": 1, "ok": 1, "present": 1, "present_ok": 1, "absent": 0, "absent_ok": 0}
    assert s["all"]["n"] == 11 and s["all"]["ok"] == 1


# ----------------------------------------------------------------------------------------------- the harness

class ScriptedModel(StubModel):
    """Answers every slot it is asked for from the sources in the prompt. ``invent`` adds a figure no source holds."""

    def __init__(self, invent: bool = False, silent: bool = False):
        super().__init__([])
        self.invent, self.silent = invent, silent

    def complete(self, *, system, prompt):
        self.calls.append({"system": system, "prompt": prompt})
        if self.silent:
            return "not json"
        asked = json.loads(prompt.split("\n\n", 1)[1])["slots"]
        out = {}
        for s in asked:
            src = {x["id"]: x["text"] for x in s["sources"]}
            ids = [x["id"] for x in s["sources"]]
            n = s["slot"]
            if n == "summary":
                text, ids = f"This project delivers {src['facts.scope']}.", ["facts.scope"]
            elif n == "timeline":
                text = f"Work starts on {src['facts.dates.kickoff']} and finishes by {src['facts.dates.deadline']}."
            elif n == "investment":
                text, ids = f"The proposed value is {src['deal.value']}.", ["deal.value"]
            elif n == "constraints_response":
                text = " ".join(f"{c[2:].rstrip('.')}, and we will respect it." for c in src["facts.constraints"].splitlines())
            else:
                text = "; ".join(l[2:] for l in src["facts.decision_makers"].splitlines()) + " will receive the updates."
            if self.invent and n == "timeline":
                text += " The work takes 16 weeks."
            out[n] = {"text": text, "sources": ids}
        return json.dumps({"slots": out})


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench-prop-seed")
    write_dataset(generate(seed=7, n_contacts=60, n_deals=8, n_documents=20), out)
    return out


def _run(dsn, world, tmp_path, model, name="r"):
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("truncate proposals, deal_facts, workflow_runs, tasks, activities cascade")
    report = tmp_path / f"{name}.md"
    rc = main(["--dsn", dsn, "--seed-dir", str(world), "--limit", "8", "--out", str(report), "--spend-log",
               str(tmp_path / "spend.jsonl"), "--workers", "2"], model=model)
    assert rc == 0
    return report.read_text()


def _num(text, label):
    return re.search(label + r".*?\*\*(\d+(?:\.\d+)?)", text).group(1)


def test_a_faithful_model_scores_full_accuracy_and_no_untraced_figure(dsn, world, tmp_path):
    text = _run(dsn, world, tmp_path, ScriptedModel())
    assert "Slot accuracy, all 11 slots: **100.0%**" in text
    assert "Untraced figures left in a finished draft (independent check, outside flags): **0** in 0 of 8 drafts" in text
    assert "Slots filled although the ground truth says no document reveals their source: **0** of" in text
    assert "probe-1: passed" in text and "probe-3: passed" in text


def test_a_model_that_invents_a_figure_is_caught_by_the_flag_not_left_in_the_draft(dsn, world, tmp_path):
    text = _run(dsn, world, tmp_path, ScriptedModel(invent=True))
    assert "outside flags): **0** in 0 of 8 drafts" in text       # nothing slipped through unflagged
    assert re.search(r"Figures the pipeline flagged as untraced \(caught before review\): [1-9]", text)
    assert not text.startswith("Slot accuracy, all 11 slots: **100.0%**") and "Slot accuracy, all 11 slots: **100.0%**" not in text


def test_a_silent_model_makes_no_drafts_and_the_report_says_so(dsn, world, tmp_path):
    text = _run(dsn, world, tmp_path, ScriptedModel(silent=True))
    assert "drafts stored: 0" in text and "failed=" in text
