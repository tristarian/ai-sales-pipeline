"""The workflow engine against a real Postgres: queue, runs, review, OFF states."""

from __future__ import annotations

import threading

import psycopg
import pytest

from ai_sales_pipeline.model import ModelError, OpenRouterModel, StubModel
from ai_sales_pipeline.workflows.sample import deal_stage_followup
from ai_sales_pipeline.workflows.base import Trigger, Workflow, approve
from ai_sales_pipeline.workflows.engine import (
    InvalidPayload, UnknownTrigger, emit, emit_pending_stage_changes, requeue, resolve_review,
)
from ai_sales_pipeline.workflows.registry import Registry
from ai_sales_pipeline.workflows.runner import Runner
from tests.conftest import connect_as


def default_registry() -> Registry:
    """These tests prove the engine with the sample workflow alone; the P5 workflows listen on the same event
    and have their own tests (test_invoices_live, test_onboarding_live)."""
    r = Registry()
    r.register(deal_stage_followup)
    return r


@pytest.fixture()
def conn(dsn):
    with connect_as(dsn, None) as c:
        c.execute("truncate workflow_runs, tasks, activities cascade")
        yield c


def _deal(conn, stage="lead"):
    org = conn.execute("insert into organizations (name) values (gen_random_uuid()::text) returning id").fetchone()[0]
    return conn.execute(
        "insert into deals (organization_id, title, stage, value, owner) values (%s,'Portal build',%s,5000,'owner-a') returning id",
        (org, stage)).fetchone()[0]


def _runs(conn):
    return conn.execute(
        "select workflow, status, error, steps, output, review from workflow_runs order by queued_at").fetchall()


def _stage_change(conn, to="qualified"):
    did = _deal(conn)
    conn.execute("update deals set stage=%s where id=%s", (to, did))
    return did


# ------------------------------------------------------------------ trigger refusal

def test_unknown_trigger_is_refused_and_nothing_is_queued(conn):
    with pytest.raises(UnknownTrigger):
        emit(conn, default_registry(), "deal.exploded", {"deal_id": "x"})
    assert _runs(conn) == []


@pytest.mark.parametrize("payload", [{}, {"deal_id": "a", "from_stage": "lead"}, {"deal_id": 5, "from_stage": "a", "to_stage": "b"}])
def test_bad_payload_is_refused_and_nothing_is_queued(conn, payload):
    with pytest.raises(InvalidPayload):
        emit(conn, default_registry(), "deal.stage_changed", payload)
    assert _runs(conn) == []


def test_emit_queues_one_run_and_is_idempotent_per_trigger_key(conn):
    payload = {"deal_id": "d1", "from_stage": "lead", "to_stage": "won"}
    a = emit(conn, default_registry(), "deal.stage_changed", payload, trigger_key="k1")
    b = emit(conn, default_registry(), "deal.stage_changed", payload, trigger_key="k1")
    assert len(a) == 1 and b == []
    rows = _runs(conn)
    assert len(rows) == 1 and rows[0][1] == "queued"


# ------------------------------------------------------------------ happy path

def test_stage_change_to_task_end_to_end(dsn, conn):
    did = _stage_change(conn, "qualified")
    reg = default_registry()
    assert emit_pending_stage_changes(conn, reg) == 1
    assert emit_pending_stage_changes(conn, reg) == 0  # already queued
    model = StubModel(["Send the qualified-lead intro pack"])
    done = Runner(dsn, reg, model).run_until_empty()
    assert [r.status for r in done] == ["succeeded"]
    (run,) = _runs(conn)
    assert run[1] == "succeeded" and run[2] is None
    assert [s["name"] for s in run[3]] == ["reads", "ai", "review", "output"]
    assert all(s["status"] == "ok" for s in run[3])
    task = conn.execute("select title, assignee, source_run_id, deal_id from tasks").fetchone()
    assert task[0] == "Send the qualified-lead intro pack" and task[1] == "owner-a" and task[3] == did
    assert task[2] is not None
    act = conn.execute("select kind, summary from activities where deal_id=%s and kind='workflow'", (did,)).fetchone()
    assert act is not None and "qualified" in act[1]
    assert "Portal build" in model.calls[0]["prompt"]


def test_runner_works_as_the_member_role(dsn, conn):
    _stage_change(conn)
    reg = default_registry()
    emit_pending_stage_changes(conn, reg)
    done = Runner(dsn, reg, StubModel(["Call them"]), role="member").run_until_empty()
    assert [r.status for r in done] == ["succeeded"]


# ------------------------------------------------------------------ OFF states

def test_failed_ai_step_is_recorded_as_failed_not_passed(dsn, conn):
    _stage_change(conn)
    reg = default_registry()
    emit_pending_stage_changes(conn, reg)
    Runner(dsn, reg, StubModel([ModelError("model down")])).run_until_empty()
    (run,) = _runs(conn)
    assert run[1] == "failed" and "model down" in run[2]
    steps = {s["name"]: s["status"] for s in run[3]}
    assert steps["reads"] == "ok" and steps["ai"] == "failed" and "output" not in steps
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0
    assert conn.execute("select count(*) from activities where kind='workflow'").fetchone()[0] == 0


def test_missing_api_key_fails_the_run_and_writes_nothing(dsn, conn):
    _stage_change(conn)
    reg = default_registry()
    emit_pending_stage_changes(conn, reg)
    Runner(dsn, reg, OpenRouterModel(api_key="")).run_until_empty()
    (run,) = _runs(conn)
    assert run[1] == "failed" and "OPENROUTER_API_KEY" in run[2]
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0


def test_empty_ai_answer_is_rejected_by_review(dsn, conn):
    _stage_change(conn)
    reg = default_registry()
    emit_pending_stage_changes(conn, reg)
    Runner(dsn, reg, StubModel(["   "])).run_until_empty()
    (run,) = _runs(conn)
    assert run[1] == "rejected" and run[5]["decision"] == "rejected"
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0


def test_long_ai_answer_waits_for_a_human_then_approve_or_reject(dsn, conn):
    _stage_change(conn)
    _stage_change(conn, "proposal")
    reg = default_registry()
    emit_pending_stage_changes(conn, reg)
    long = "x" * 400
    Runner(dsn, reg, StubModel([long, long])).run_until_empty()
    assert [r[1] for r in _runs(conn)] == ["awaiting_review", "awaiting_review"]
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0
    ids = [r[0] for r in conn.execute("select id from workflow_runs order by queued_at")]
    resolve_review(conn, reg, ids[0], approve=True, reviewer="sam@example.com")
    resolve_review(conn, reg, ids[1], approve=False, reviewer="sam@example.com")
    assert [r[1] for r in _runs(conn)] == ["succeeded", "rejected"]
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 1
    assert _runs(conn)[0][5]["reviewer"] == "sam@example.com"
    with pytest.raises(ValueError):
        resolve_review(conn, reg, ids[0], approve=True, reviewer="sam@example.com")  # already resolved


def test_output_failure_rolls_back_its_partial_writes(dsn, conn):
    def bad_output(c, ctx):
        c.execute("insert into tasks (title) values ('half-written')")
        raise RuntimeError("disk full")

    reg = Registry()
    reg.register(Workflow(name="half", trigger=Trigger("t.go", {}), reads=lambda c, p: {},
                          ai_step=None, review=lambda ctx: approve(), output=bad_output))
    emit(conn, reg, "t.go", {})
    Runner(dsn, reg, StubModel([])).run_until_empty()
    (run,) = _runs(conn)
    assert run[1] == "failed" and "disk full" in run[2]
    assert conn.execute("select count(*) from tasks").fetchone()[0] == 0


def test_reads_failure_for_a_missing_deal_fails_the_run(dsn, conn):
    reg = default_registry()
    emit(conn, reg, "deal.stage_changed",
         {"deal_id": "00000000-0000-0000-0000-000000000000", "from_stage": "lead", "to_stage": "won"})
    Runner(dsn, reg, StubModel(["x"])).run_until_empty()
    (run,) = _runs(conn)
    assert run[1] == "failed" and "deal" in run[2].lower()
    assert run[3][0]["name"] == "reads" and run[3][0]["status"] == "failed"


def test_a_queued_run_for_an_unregistered_workflow_fails(dsn, conn):
    conn.execute("insert into workflow_runs (workflow, trigger_event) values ('ghost', 'x.y')")
    Runner(dsn, default_registry(), StubModel([])).run_until_empty()
    (run,) = _runs(conn)
    assert run[1] == "failed" and "ghost" in run[2]


def test_requeue_only_accepts_failed_runs(dsn, conn):
    _stage_change(conn)
    reg = default_registry()
    emit_pending_stage_changes(conn, reg)
    Runner(dsn, reg, StubModel([ModelError("down")])).run_until_empty()
    rid = conn.execute("select id from workflow_runs").fetchone()[0]
    requeue(conn, rid)
    assert _runs(conn)[0][1] == "queued"
    Runner(dsn, reg, StubModel(["Retry call"])).run_until_empty()
    assert _runs(conn)[0][1] == "succeeded"
    assert conn.execute("select attempts from workflow_runs").fetchone()[0] == 2
    with pytest.raises(ValueError):
        requeue(conn, rid)  # succeeded runs are not requeued


# ------------------------------------------------------------------ the queue itself

def test_two_workers_never_run_the_same_job_twice(dsn, conn):
    reg = Registry()
    seen: list[str] = []
    lock = threading.Lock()

    def out(c, ctx):
        with lock:
            seen.append(ctx.payload["n"])
        return {}

    reg.register(Workflow(name="count", trigger=Trigger("t.count", {"n": str}), reads=lambda c, p: {},
                          ai_step=None, review=lambda ctx: approve(), output=out))
    for i in range(24):
        emit(conn, reg, "t.count", {"n": str(i)}, trigger_key=f"k{i}")
    threads = [threading.Thread(target=lambda: Runner(dsn, reg, StubModel([])).run_until_empty()) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(seen, key=int) == [str(i) for i in range(24)]
    assert conn.execute("select count(*) from workflow_runs where status='succeeded'").fetchone()[0] == 24
    assert conn.execute("select max(attempts) from workflow_runs").fetchone()[0] == 1


def test_agent_readonly_cannot_enqueue_or_claim(dsn, conn):
    with connect_as(dsn, "agent_readonly") as ro:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            emit(ro, default_registry(), "deal.stage_changed", {"deal_id": "a", "from_stage": "x", "to_stage": "y"})
