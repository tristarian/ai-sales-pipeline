"""The bench harness end to end on a small seeded world with a stubbed model: it runs the real workflow,
reads the scores back from the tables, and writes the report."""

from __future__ import annotations

import json

import pytest

from ai_sales_pipeline.bench.extraction import main, select_sample
from ai_sales_pipeline.model import StubModel
from ai_sales_pipeline.seed.generator import generate
from ai_sales_pipeline.seed.render import write_dataset


class AlwaysEmpty(StubModel):
    def __init__(self):
        super().__init__([])

    def complete(self, *, system, prompt):
        self.calls.append({"system": system, "prompt": prompt})
        return "{}"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench-seed")
    write_dataset(generate(seed=7, n_contacts=60, n_deals=8, n_documents=20), out)
    return out


def test_select_sample_takes_whole_deals_in_id_order(world):
    truth = json.loads((world / "ground_truth.json").read_text())
    sample = select_sample(truth, 9)
    assert 0 < len(sample) <= 9
    deals = {truth["documents"][d]["deal_id"] for d in sample}
    for deal in deals:  # every document of a chosen deal is in the sample
        assert {d for d, v in truth["documents"].items() if v["deal_id"] == deal} <= set(sample)


def test_bench_with_a_model_that_finds_nothing_scores_zero_recall_and_asks_about_everything(dsn, world, tmp_path):
    report = tmp_path / "report.md"
    rc = main(["--dsn", dsn, "--seed-dir", str(world), "--limit", "20", "--out", str(report), "--spend-log",
               str(tmp_path / "spend.jsonl"), "--workers", "2"], model=AlwaysEmpty())
    assert rc == 0
    text = report.read_text()
    assert "| scope |" in text and "| **all fields (micro)** |" in text
    assert "Missing-detail recall: **100.0%**" in text      # nothing was found, so every truly missing field was asked about
    assert "stated although absent" in text.lower() or "Stated although absent" in text
    assert "0 of" in text                                    # no hallucination from a silent model
    assert "Planted-instruction probes" in text and "passed" in text
