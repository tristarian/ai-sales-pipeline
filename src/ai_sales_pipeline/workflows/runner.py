"""The runner: a Postgres-backed queue (no Redis) that executes workflow runs.

The queue is the ``workflow_runs`` table. A worker claims the oldest queued run
with ``FOR UPDATE SKIP LOCKED`` in a single statement, so two workers never take
the same run. Every run records its steps, its output or its error.
"""

from __future__ import annotations

import socket
import time
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg

from ..model import ModelClient
from .base import RunContext, Workflow
from .engine import jsonb
from .registry import Registry

CLAIM_SQL = """
update workflow_runs set status = 'running', locked_by = %s, started_at = now(), finished_at = null,
       attempts = attempts + 1, error = null, steps = '[]'::jsonb, output = null, review = null
 where id = (select id from workflow_runs where status = 'queued'
              order by queued_at, id for update skip locked limit 1)
returning id, workflow, payload
"""


@dataclass(frozen=True)
class RunResult:
    run_id: uuid.UUID
    workflow: str
    status: str
    error: str | None = None


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def finish_with_output(conn: psycopg.Connection, wf: Workflow, run_id: Any, payload: dict[str, Any],
                       steps: list[dict[str, Any]], review: dict[str, Any]) -> str:
    """Run the output step and mark the run succeeded in ONE transaction; on error the writes roll back
    and the run is marked failed."""
    ctx = RunContext(run_id=run_id, payload=payload, ai=review.get("ai"))
    started = time.monotonic()
    try:
        with conn.transaction():
            ctx.reads = wf.reads(conn, payload)
            out = wf.output(conn, ctx)
            done = steps + [{"name": "output", "status": "ok", "ms": int((time.monotonic() - started) * 1000)}]
            conn.execute(
                "update workflow_runs set status = 'succeeded', output = %s, steps = %s, review = %s, finished_at = now() "
                "where id = %s",
                (jsonb(out), jsonb(done), jsonb(review), run_id),
            )
        return "succeeded"
    except Exception as exc:  # noqa: BLE001 - any output failure is recorded, never swallowed
        failed = steps + [{"name": "output", "status": "failed", "error": _error_text(exc)}]
        conn.execute(
            "update workflow_runs set status = 'failed', error = %s, steps = %s, review = %s, finished_at = now() where id = %s",
            (_error_text(exc), jsonb(failed), jsonb(review), run_id),
        )
        return "failed"


class Runner:
    def __init__(self, dsn: str, registry: Registry, model: ModelClient, *,
                 worker_id: str | None = None, role: str | None = None):
        self.dsn = dsn
        self.registry = registry
        self.model = model
        self.role = role
        self.worker_id = worker_id or f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"

    def _connect(self) -> psycopg.Connection:
        conn = psycopg.connect(self.dsn, autocommit=True)
        if self.role:
            conn.execute(f"set role {self.role}")
        return conn

    def run_next(self) -> RunResult | None:
        with self._connect() as conn:
            row = conn.execute(CLAIM_SQL, (self.worker_id,)).fetchone()
            if row is None:
                return None
            run_id, name, payload = row
            return self._execute(conn, run_id, name, payload)

    def run_until_empty(self, max_runs: int = 10_000) -> list[RunResult]:
        results: list[RunResult] = []
        while len(results) < max_runs:
            result = self.run_next()
            if result is None:
                break
            results.append(result)
        return results

    # ------------------------------------------------------------------ one run
    def _fail(self, conn: psycopg.Connection, run_id: Any, name: str, steps: list[dict[str, Any]], exc: BaseException) -> RunResult:
        err = _error_text(exc)
        conn.execute(
            "update workflow_runs set status = 'failed', error = %s, steps = %s, finished_at = now() where id = %s",
            (err, jsonb(steps), run_id),
        )
        return RunResult(run_id, name, "failed", err)

    def _execute(self, conn: psycopg.Connection, run_id: Any, name: str, payload: dict[str, Any]) -> RunResult:
        steps: list[dict[str, Any]] = []
        try:
            wf = self.registry.get(name)
        except Exception as exc:  # noqa: BLE001
            return self._fail(conn, run_id, name, steps, exc)
        ctx = RunContext(run_id=run_id, payload=payload)

        def timed(step: str, fn):
            t0 = time.monotonic()
            try:
                value = fn()
            except Exception as exc:
                steps.append({"name": step, "status": "failed", "error": _error_text(exc),
                              "ms": int((time.monotonic() - t0) * 1000)})
                raise
            steps.append({"name": step, "status": "ok", "ms": int((time.monotonic() - t0) * 1000)})
            return value

        try:
            ctx.reads = timed("reads", lambda: wf.reads(conn, payload))
            if wf.ai_step is None:
                steps.append({"name": "ai", "status": "skipped"})
            else:
                step = wf.ai_step
                ctx.ai = timed("ai", lambda: step.parse(self.model.complete(
                    system=step.system, prompt=step.build_prompt(ctx.reads))))
            decision = timed("review", lambda: wf.review(ctx))
        except Exception as exc:  # noqa: BLE001 - recorded as a failed run, never passed silently
            return self._fail(conn, run_id, name, steps, exc)

        review = {"decision": decision.status, "reason": decision.reason, "ai": ctx.ai}
        if decision.status == "rejected":
            conn.execute(
                "update workflow_runs set status = 'rejected', review = %s, steps = %s, finished_at = now() where id = %s",
                (jsonb(review), jsonb(steps), run_id))
            return RunResult(run_id, name, "rejected", decision.reason)
        if decision.status == "needs_human":
            conn.execute(
                "update workflow_runs set status = 'awaiting_review', review = %s, steps = %s where id = %s",
                (jsonb(review), jsonb(steps), run_id))
            return RunResult(run_id, name, "awaiting_review", decision.reason)
        if decision.status != "approved":
            return self._fail(conn, run_id, name, steps, ValueError(f"review returned unknown decision {decision.status!r}"))
        status = finish_with_output(conn, wf, run_id, payload, steps, review)
        err = conn.execute("select error from workflow_runs where id = %s", (run_id,)).fetchone()[0]
        return RunResult(run_id, name, status, err)
