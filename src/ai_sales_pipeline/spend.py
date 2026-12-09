"""Spend cap and log for paid model calls.

The cap is enforced BEFORE each call: the worst case of the call (its prompt plus the full output
allowance, at list price) is added to what is already spent, and the call is refused if that passes the
cap. Spend from earlier runs counts: the log is read when the ledger opens. Every call appends one JSON line
with its tokens and cost.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .model import ModelError

# USD per token (prompt, completion): OpenRouter list prices.
PRICES: dict[str, tuple[float, float]] = {
    "anthropic/claude-haiku-5.5": (0.0000001, 0.0000005),
}
UNKNOWN_PRICE = (0.00001, 0.00005)  # an unknown model is priced high so the cap still bites
CHARS_PER_TOKEN = 3.0  # pessimistic for English prose


class SpendCapExceeded(ModelError):
    """The next call could take total spend past the cap, so it was not sent."""


def price_for(model: str) -> tuple[float, float]:
    return PRICES.get(model, UNKNOWN_PRICE)


def cost_of(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    p, c = price_for(model)
    return prompt_tokens * p + completion_tokens * c


class SpendLedger:
    def __init__(self, path: Path | str, cap_usd: float, label: str = ""):
        self.path = Path(path)
        self.cap = cap_usd
        self.label = label
        self._lock = threading.Lock()
        self.total = 0.0
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.total += float(json.loads(line).get("cost_usd", 0.0))

    def worst_case(self, model: str, prompt_chars: int, max_tokens: int) -> float:
        return cost_of(model, int(prompt_chars / CHARS_PER_TOKEN) + 1, max_tokens)

    def check(self, model: str, prompt_chars: int, max_tokens: int) -> None:
        with self._lock:
            est = self.worst_case(model, prompt_chars, max_tokens)
            if self.total + est > self.cap:
                raise SpendCapExceeded(
                    f"spend cap ${self.cap:.2f} would be passed (spent ${self.total:.4f}, "
                    f"this call up to ${est:.4f}); call not sent")

    def record(self, model: str, prompt_tokens: int, completion_tokens: int, cost_usd: float) -> None:
        with self._lock:
            self.total += cost_usd
            row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "label": self.label, "model": model,
                   "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                   "cost_usd": round(cost_usd, 8), "cumulative_usd": round(self.total, 8)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
