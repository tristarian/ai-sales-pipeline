"""The one model wrapper: OpenRouter, key from the environment. No network in tests."""

from __future__ import annotations

import json

import httpx
import pytest

from ai_sales_pipeline.model import DEFAULT_MODEL, ModelError, OpenRouterModel, StubModel, model_from_env


class RecordedTransport(httpx.BaseTransport):
    """Answers with a fixed response and records every request it sees."""

    def __init__(self, response: httpx.Response | Exception):
        self.response = response
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _ok(text="hello"):
    return httpx.Response(200, json={
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 3},
    })


def test_default_model_is_haiku_via_openrouter():
    assert DEFAULT_MODEL == "anthropic/claude-haiku-5.5"


def test_no_key_refuses_before_any_request():
    t = RecordedTransport(_ok())
    m = OpenRouterModel(api_key="", transport=t)
    with pytest.raises(ModelError, match="OPENROUTER_API_KEY"):
        m.complete(system="s", prompt="p")
    assert t.requests == []


def test_success_sends_bearer_model_and_messages_and_tracks_usage():
    t = RecordedTransport(_ok("a follow-up"))
    m = OpenRouterModel(api_key="k-test", transport=t)
    assert m.complete(system="be brief", prompt="hi") == "a follow-up"
    (req,) = t.requests
    assert req.headers["authorization"] == "Bearer k-test"
    body = json.loads(req.content)
    assert body["model"] == DEFAULT_MODEL
    assert [x["role"] for x in body["messages"]] == ["system", "user"]
    assert m.usage == {"prompt_tokens": 11, "completion_tokens": 3, "calls": 1}


@pytest.mark.parametrize("response", [
    httpx.Response(500, text="boom"),
    httpx.Response(429, json={"error": {"message": "rate limited"}}),
    httpx.Response(200, json={"choices": []}),
    httpx.Response(200, text="not json"),
    httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
    httpx.ConnectError("model down"),
    httpx.ReadTimeout("slow"),
])
def test_every_failure_mode_raises_model_error(response):
    m = OpenRouterModel(api_key="k", transport=RecordedTransport(response))
    with pytest.raises(ModelError):
        m.complete(system="s", prompt="p")


def test_model_from_env_reads_the_key_and_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "abc")
    monkeypatch.setenv("ASP_MODEL", "anthropic/other")
    m = model_from_env()
    assert m.api_key == "abc" and m.model == "anthropic/other"
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ModelError):
        model_from_env().complete(system="s", prompt="p")


def test_stub_model_scripts_answers_and_failures():
    s = StubModel(["one", ModelError("down")])
    assert s.complete(system="s", prompt="a") == "one"
    with pytest.raises(ModelError):
        s.complete(system="s", prompt="b")
    assert [c["prompt"] for c in s.calls] == ["a", "b"]
