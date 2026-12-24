# ai-sales-pipeline

An internal CRM and proposal-automation system for a small service business:
leads and clients, a pipeline board, AI reading of client documents, proposal
drafts from templates, and follow-ups that never slip. Everything is structured
data, and new workflows plug in without a rebuild.

© Tristarian. All rights reserved.

## Stack

Python 3.12, PostgreSQL (Supabase-compatible, row-level security with the roles
`admin`, `member` and `agent_readonly`), a Postgres-backed job queue (no Redis),
and one model wrapper (OpenRouter, `anthropic/claude-haiku-5.5` by default, key
from `OPENROUTER_API_KEY`). FastAPI, Jinja2 and HTMX serve the screens ([screens](docs/web.md)).

## Milestones

One pull request each, merged in order.

| # | Milestone | Status |
|---|-----------|--------|
| P1 | Data model, workflow plug-in engine, seeded dataset | merged |
| P2 | Document intelligence (upload, text, fixed-schema extraction, citations, bench) | merged |
| P3 | Proposal generation from templates, review queue, PDF and DOCX export | merged |
| P4 | Follow-up sequences, tasks, reminders, calendar | merged |
| P5 | Two extra workflows (invoice from a won deal, client onboarding) | merged |
| P6 | Screens: pipeline board, deal page, review queue, sequences, admin | merged |
| P7 | Docs site, publish prep | this branch |

## What P6 adds

```
src/ai_sales_pipeline/web/       FastAPI app, session auth, the five screens, templates and static assets
docs/screenshots/                board, deal, proposals, sequences, admin
docs/web.md
```

The screens are FastAPI, Jinja2 and HTMX — no single-page-app framework, and the only
scripts are a drag handler and citation pop-ups. Every screen calls the same modules the
CLI and the workflows call: there is no second copy of any rule. Sign-in is a session
cookie; the three database roles are the permission model, and `agent_readonly` sees
everything and writes nothing. The admin page reads the spend log and the mail/calendar
connections the rest of the system uses. Details: [screens](docs/web.md).

A 80-second silent walkthrough of the screens: [docs/walkthrough.mp4](docs/walkthrough.mp4).

A security review of P1-P5 (auth/RLS, SQL injection, prompt injection, mail and calendar,
secrets in logs, exports) is recorded with its evidence: one LOW finding fixed with a red
test, four informational findings noted, the rest verified clean —
[security review](docs/security-review-p1-p5-2026-12-09.md).

## What P5 adds

```
src/ai_sales_pipeline/workflows/invoice_generation.py   deal won -> a draft invoice (event deal.stage_changed)
src/ai_sales_pipeline/workflows/client_onboarding.py    deal won -> checklist tasks and a welcome email draft
src/ai_sales_pipeline/billing/     line items, invoice build with the P3 figure trace, review queue, PDF export, asp-invoices
src/ai_sales_pipeline/onboarding/  the onboarding template and the creation step
src/ai_sales_pipeline/outbox.py    email that waits for a person; sends through the P4 SMTP sender; asp-outbox
src/ai_sales_pipeline/schema/migrations/0008_invoices_onboarding.sql   the rules held in the database
docs/invoices-onboarding.md
```

Two small modules registered in one place, with no change to the engine, the queue or the runner. An invoice is
drafted from the accepted proposal's line items; every figure traces to a source or is flagged, a person approves it,
and only then can a PDF exist or an email go out. Onboarding creates its checklist once per deal. Neither workflow makes
a model call. Details: [invoices and onboarding](docs/invoices-onboarding.md).

## What P4 adds

```
src/ai_sales_pipeline/followups/   sequences, SMTP and IMAP edges, templates, tasks and reminders, calendar sync, asp-followups
src/ai_sales_pipeline/schema/migrations/0007_followups.sql   approval, stop and activity-log rules held in the database
docs/followups.md
```

A sequence (day 0, 3 and 7 by default) sends templated email over SMTP, but only steps a person approved. It stops when
the contact replies (an IMAP poll) or the deal changes stage; when the mail server is down it pauses and opens a task
instead of skipping a step. Meetings are read from an ICS feed (a Google Calendar path exists behind an off-by-default
flag) and logged as activities. No model writes any copy in this milestone. Details: [follow-ups](docs/followups.md).

## What P3 adds

```
src/ai_sales_pipeline/proposals/   templates with slots, sources, figure tracing, review queue, PDF and DOCX export, asp-proposals
src/ai_sales_pipeline/workflows/proposal_generation.py   event proposal.requested -> a draft
src/ai_sales_pipeline/bench/proposals.py                 asp-bench-proposals
docs/eval/proposals-report-heldout.md, proposals-report.md
```

Measured on a held-out set (a new seeded world, seed 20261210, prompt frozen before it was run): slot accuracy 99.5% over
all 11 slots (99.0% over the 5 model-written slots), 0 untraced figures left in 120 finished drafts, 0 slots filled
without a source. Details: [proposal generation](docs/proposals.md), [held-out report](docs/eval/proposals-report-heldout.md).

## What P2 adds

```
src/ai_sales_pipeline/documents/   upload to text, escaped prompt, evidence check, deal merge, storage
src/ai_sales_pipeline/workflows/document_extraction.py   the extraction workflow (event document.uploaded)
src/ai_sales_pipeline/bench/       asp-bench-extraction: scores against the seeded ground truth
src/ai_sales_pipeline/spend.py     spend cap and log
docs/eval/extraction-report-heldout.md, extraction-report.md   generated by the bench
```

Measured on a held-out set (a new seeded world, seed 20261209, scored once with the prompt frozen): micro F1 97.5%
(precision 97.2%, recall 97.7%), missing-detail recall 97.4%, hallucination rate 2.7%. On the tuning set the prompt was
revised against: F1 97.6%, missing-detail recall 98.0%, hallucination rate 1.1%.

Details: [document intelligence](docs/documents.md), [held-out report](docs/eval/extraction-report-heldout.md),
[tuning-set report](docs/eval/extraction-report.md).

## What P1 contains

```
src/ai_sales_pipeline/
  schema/migrations/   0001 tables, 0002 triggers (updated_at, activity log), 0003 row-level security
  db.py                forward-only SQL migrations, connection helpers
  model.py             the one model wrapper (OpenRouter) and a scripted StubModel for tests
  workflows/           Workflow shape, registry, engine (emit, review), runner (Postgres queue), sample workflow
  seed/                seeded generator: contacts, deals, documents as PDF/DOCX/TXT, ground truth
  cli.py               asp-migrate, asp-worker
tests/                 pytest suite; live tests run against a real Postgres
docs/                  architecture, workflow guide, seed dataset
```

Details: [architecture](docs/architecture.md), [writing a workflow](docs/workflows.md),
[the seeded dataset and its ground truth](docs/seed-dataset.md).

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev,seed]"

export ASP_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/asp
asp-migrate                                  # apply the schema
asp-generate-seed --out seed-out --load      # write the dataset and load it
asp-worker --once                            # turn stage changes into follow-up tasks (needs OPENROUTER_API_KEY)

export ASP_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres
python -m pytest -q                          # live tests create and drop their own scratch databases
```

Without `OPENROUTER_API_KEY` the AI step fails and the run is recorded as failed;
nothing is guessed or written.

## Documentation

The full site builds from `docs/` with mkdocs-material:

```bash
pip install -e ".[docs]"
mkdocs build --strict    # strict: any broken link or warning fails the build
mkdocs serve             # http://127.0.0.1:8000
```

The bench reports under `docs/eval/` are generated by the bench commands and are not
edited by hand; every number in them comes from the recorded run named in the report.

## Tests and CI

Red tests come first for every behaviour, and the off states are proven: an unknown
trigger or a bad payload is refused before anything is queued, a failed AI step is
recorded as a failed run with no output, a failed output step rolls back its writes,
and `agent_readonly` cannot write even if a grant were added. CI runs pytest against a
`pgvector/pgvector:pg17` service with `set -o pipefail`, fails if the summary contains
`N failed`, fails if the live tests were skipped, and scans the full history with gitleaks.
