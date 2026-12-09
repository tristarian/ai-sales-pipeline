"""Spend cap and log: enforced BEFORE each call; every call logs tokens and cost."""

from __future__ import annotations

import json

import httpx
import pytest

from ai_sales_pipeline.model import ModelError, OpenRouterModel
from ai_sales_pipeline.spend import SpendCapExceeded, SpendLedger


def transport(cost=0.001, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}],
                                         "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "cost": cost}})
    return httpx.MockTransport(handler)


def test_each_call_is_logged_with_tokens_and_cost(tmp_path):
    log = tmp_path / "spend.jsonl"
    ledger = SpendLedger(log, cap_usd=1.0, label="t")
    m = OpenRouterModel(api_key="k", transport=transport(0.0012), ledger=ledger)
    m.complete(system="s", prompt="p")
    m.complete(system="s", prompt="p")
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    assert len(rows) == 2
    assert rows[0]["prompt_tokens"] == 1000 and rows[0]["completion_tokens"] == 200
    assert rows[0]["cost_usd"] == pytest.approx(0.0012) and rows[1]["cumulative_usd"] == pytest.approx(0.0024)
    assert rows[0]["model"] == "anthropic/claude-haiku-5.5" and rows[0]["label"] == "t"
    assert "api_key" not in json.dumps(rows) and "Bearer" not in json.dumps(rows)


def test_a_call_that_would_pass_the_cap_is_refused_before_anything_is_sent(tmp_path):
    sent: list = []
    ledger = SpendLedger(tmp_path / "s.jsonl", cap_usd=0.0001)
    m = OpenRouterModel(api_key="k", transport=transport(calls=sent), ledger=ledger, max_tokens=4000)
    with pytest.raises(SpendCapExceeded):
        m.complete(system="s", prompt="p" * 4000)
    assert sent == []
    assert issubclass(SpendCapExceeded, ModelError)


def test_spend_from_earlier_runs_counts_toward_the_cap(tmp_path):
    log = tmp_path / "s.jsonl"
    log.write_text(json.dumps({"cost_usd": 3.999, "cumulative_usd": 3.999}) + "\n")
    ledger = SpendLedger(log, cap_usd=4.0)
    assert ledger.total == pytest.approx(3.999)
    sent: list = []
    m = OpenRouterModel(api_key="k", transport=transport(calls=sent), ledger=ledger, max_tokens=4000)
    with pytest.raises(SpendCapExceeded):
        m.complete(system="s", prompt="p" * 40000)
    assert sent == []


def test_cost_falls_back_to_the_price_table_when_the_api_reports_none(tmp_path):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}],
                                         "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0}})
    ledger = SpendLedger(tmp_path / "s.jsonl", cap_usd=4.0)
    OpenRouterModel(api_key="k", transport=httpx.MockTransport(handler), ledger=ledger).complete(system="s", prompt="p")
    assert ledger.total == pytest.approx(0.10)  # 1M prompt tokens at $0.10 per million


def test_no_key_still_refuses_before_spending(tmp_path):
    ledger = SpendLedger(tmp_path / "s.jsonl", cap_usd=4.0)
    with pytest.raises(ModelError):
        OpenRouterModel(api_key="", ledger=ledger).complete(system="s", prompt="p")
    assert ledger.total == 0
