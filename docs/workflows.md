# Writing a workflow

A workflow is a plain `Workflow` value:

```python
Workflow(
    name="deal_stage_followup",
    trigger=Trigger("deal.stage_changed", {"deal_id": str, "from_stage": str, "to_stage": str}),
    reads=reads,        # (conn, payload) -> dict      read what the AI step needs
    ai_step=AIStep(system=..., build_prompt=...),      # or None for a workflow with no model call
    review=review,      # (RunContext) -> approve() | needs_human(reason) | reject(reason)
    output=output,      # (conn, RunContext) -> dict   the only step that writes
)
```

Register it in one place, `workflows/__init__.py` (`WORKFLOWS`). The engine, the queue and the
run records never change. The sample, `workflows/sample.py`, turns a deal stage change into an
activity plus a follow-up task.

## How a run behaves

1. `emit` refuses an event nobody listens for (`UnknownTrigger`) and a payload with a missing or
   wrongly typed field (`InvalidPayload`) before anything is queued.
2. The runner records each step in `workflow_runs.steps` (name, status, milliseconds, error).
3. A failure in reads, the AI step or review marks the run `failed` with the error text. The
   output step does not run. A failed AI step is never passed on silently.
4. Review returns one of three decisions. `approved` runs the output; `rejected` ends the run
   (`rejected`); `needs_human` parks it as `awaiting_review` until `resolve_review` approves or
   rejects it.
5. The output step and the `succeeded` status are written in one transaction. If output raises,
   its writes roll back and the run is `failed`.
