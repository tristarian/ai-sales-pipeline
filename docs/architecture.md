# Architecture (P1)

```
 deals / contacts writes ──► triggers ──► activities (append-only log)
                                              │ kind = stage_change
                                              ▼
        emit_pending_stage_changes ──► workflow_runs (status = queued)   <- the queue
                                              │ FOR UPDATE SKIP LOCKED
                                              ▼
              Runner:  reads ─► AI step ─► review ─► output
                                   │          │         │
                              model wrapper   │      one transaction
                              (OpenRouter)    ├─ needs_human ─► awaiting_review ─► resolve_review
                                              └─ rejected
```

## Data model

`organizations`, `contacts`, `deals` (stage, value, owner), `activities`, `documents`,
`proposals`, `sequences`, `tasks`, `workflow_runs`. Stages: lead, qualified, proposal,
negotiation, won, lost (a CHECK constraint, so the database refuses anything else).

**Activity log.** An insert, update or delete on `deals` or `contacts` writes an activity
in the same transaction (trigger `log_activity`). A stage change is its own kind
(`stage_change`, with `from` and `to`); other changes list the changed columns; a no-op
update logs nothing; deleting a deal keeps its history. The actor comes from the session
setting `app.actor` (see `db.set_actor`), else the database role. Notes, emails, calls and
meetings are inserted as activities by people and workflows.

## Row-level security

RLS is enabled and forced on every application table.

| Role | Can do |
|------|--------|
| `admin` | everything |
| `member` | select, insert, update; the activity log is insert-only; no deletes |
| `agent_readonly` | select only; no write policy exists, so a write is refused even if a grant is added |

The activity trigger runs as the invoking role, so the log honours the same rules.
Roles are cluster-wide; migration `0003` creates them only when absent. A later migration
that adds a table must enable RLS, add its policies and grants, and extend the RLS test.

## The queue

The queue is the `workflow_runs` table, so a run and its job are one row and nothing can
get out of step. A worker claims the oldest queued run with a single
`UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1)`; two workers never
take the same run (tested with four threads over 24 runs). `unique (workflow, trigger_key)`
makes a trigger queue a workflow once. Retry is explicit: `requeue` accepts only failed runs.

## Model wrapper

`model.OpenRouterModel` is the only place a model is called: `anthropic/claude-haiku-5.5`
by default (`ASP_MODEL` overrides), key from `OPENROUTER_API_KEY`. With no key it raises
before sending anything; HTTP errors, timeouts and unreadable bodies raise `ModelError`.
Token usage is tracked on the instance. Tests use `StubModel`; P1 makes no paid calls.
