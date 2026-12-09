"""The one model wrapper. Every AI step in the system goes through here.

Default: OpenRouter, ``anthropic/claude-haiku-5.5``, key from the environment
variable ``OPENROUTER_API_KEY``. With no key, or when the model is unreachable,
``complete`` raises :class:`ModelError`; callers record the failure, they never
substitute a made-up answer. Tests use :class:`StubModel`.
"""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING, Protocol

import httpx

DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
OPENROUTER_URL = "https://openrouter.ai/api/v1"


if TYPE_CHECKING:
    from .spend import SpendLedger


class ModelError(RuntimeError):
    """The model could not produce an answer (no key, network, HTTP, bad body)."""


class ModelClient(Protocol):
    def complete(self, *, system: str, prompt: str) -> str: ...


class OpenRouterModel:
    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        *,
        base_url: str = OPENROUTER_URL,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        ledger: "SpendLedger | None" = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        json_mode: bool = False,
    ):
        self.api_key = os.environ.get("OPENROUTER_API_KEY", "") if api_key is None else api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self.ledger = ledger
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.json_mode = json_mode
        self._lock = threading.Lock()
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}

    def complete(self, *, system: str, prompt: str) -> str:
        if not self.api_key:
            raise ModelError("OPENROUTER_API_KEY is not set; refusing to call the model")
        body: dict = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        }
        if self.max_tokens is not None:
            body["max_tokens"] = self.max_tokens
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.ledger is not None:
            body["usage"] = {"include": True}
            # refused before anything is sent when the worst case of this call passes the cap
            self.ledger.check(self.model, len(system) + len(prompt), self.max_tokens or 4096)
        try:
            with httpx.Client(transport=self._transport, timeout=self.timeout) as client:
                resp = client.post(
                    f"{self.base_url}/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
        except httpx.HTTPError as exc:
            raise ModelError(f"model request failed: {type(exc).__name__}: {exc}") from exc
        if resp.status_code != 200:
            raise ModelError(f"model returned HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"model returned an unreadable body: {resp.text[:200]}") from exc
        if not isinstance(content, str):
            raise ModelError("model returned no text content")
        usage = data.get("usage") or {}
        pt, ct = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        with self._lock:
            self.usage["calls"] += 1
            self.usage["prompt_tokens"] += pt
            self.usage["completion_tokens"] += ct
        if self.ledger is not None:
            from .spend import cost_of

            cost = usage.get("cost")
            self.ledger.record(self.model, pt, ct, float(cost) if cost is not None else cost_of(self.model, pt, ct))
        return content


def model_from_env() -> OpenRouterModel:
    return OpenRouterModel(
        api_key=os.environ.get("OPENROUTER_API_KEY", ""),
        model=os.environ.get("ASP_MODEL", DEFAULT_MODEL),
    )


class StubModel:
    """Scripted answers for tests. An item that is an exception is raised."""

    def __init__(self, responses: list[str | Exception]):
        self._responses = list(responses)
        self.calls: list[dict[str, str]] = []

    def complete(self, *, system: str, prompt: str) -> str:
        self.calls.append({"system": system, "prompt": prompt})
        if not self._responses:
            raise ModelError("StubModel has no scripted answer left")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
