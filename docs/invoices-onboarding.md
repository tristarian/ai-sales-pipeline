# Invoices and client onboarding (P5)

Two workflows that prove the plug-in shape: each is a small module (`workflows/invoice_generation.py`,
`workflows/client_onboarding.py`) built from the same five parts as every other workflow (trigger, reads, AI step,
review, output) and registered in `workflows/__init__.py`. The engine, the queue and the runner are untouched.
Both listen to `deal.stage_changed`. A change to any stage other than won, and a deal that has already left won, are
recorded as a skipped run (status `succeeded`, output `{"skipped": ...}`) and write nothing.

Neither has an AI step (`ai_step=None`): an invoice is arithmetic over stored figures and an onboarding is a template,
so a model would add risk and no value. They make no model call and cost nothing to run.

## Invoice generation

```
deal -> won
  reads    the deal, its organization and primary contact, the accepted proposal, its line items
  review   the line items add up to something (otherwise rejected)
  output   one DRAFT invoice (number, dates, lines, total, body, flags, sources) and an activity
```

* **Accepted proposal.** The deal's most recent proposal that a person approved (a sent one first). A deal with none, or
  whose proposal has no line items, fails the run with a clear error; fix the proposal and `requeue` the run.
* **Line items.** `proposal_line_items` (quantity, unit price, and an amount the database computes). They change only
  while the proposal is a draft. `billing.lines.add_line_item` adds one.
* **Number and dates.** `INV-<year>-<4 digits>` from a counter that rolls back with a failed draft, so there are no gaps.
  Issue date is the day the run writes the draft; due date is 30 days later (`billing.PAYMENT_TERMS_DAYS`).
* **Every figure traces.** `billing/build.py` writes the invoice section by section and cites sources for each
  (`deal.value`, `proposal.total`, `proposal.line.N`, `system.number`, `system.issue_date`, `system.due_date`,
  `system.terms_days`). A figure that no cited source contains is wrapped as `[[UNVERIFIED: ...]]` by the P3 code
  (`proposals/trace.py`), which is reused, not copied. The total is the sum of the line amounts, so it traces only when the
  accepted proposal or the deal states that same figure; if they disagree it is flagged for a person to resolve.
* **Review queue.** `billing/queue.py` (and `asp-invoices`): edit a draft (new figures are flagged again), approve
  (flags must be edited out or acknowledged) or reject. The database holds the same rules (draft -> approved | rejected,
  approved -> sent, content frozen after the draft, a reviewer on record) so a direct update cannot skip a step.
* **PDF.** `export_invoice` refuses anything that is not approved; no PDF exists before approval.
* **Send.** `billing.mailing.queue_invoice_email` drafts the email (to the deal's primary contact, figures traced by the
  same code) into the outbox. It needs an approved invoice, and the outbox needs a second approval of the message before
  it hands it to the P4 SMTP sender, with the PDF attached. After the send the invoice is marked `sent`.
* **Idempotent.** A deal that reaches won twice is invoiced once: the second run finds the live invoice and skips, and the
  database refuses a second live invoice for a deal (a rejected one may be drafted again).

## Client onboarding

```
deal -> won
  reads    the deal, its primary contact, whether it was onboarded already
  review   a contact without a usable email parks the run for a person (needs_human)
  output   checklist tasks (P4 tasks module, assigned to the deal owner), a pending welcome email, an activity
```

* **Templates.** `onboarding/templates/default.toml`: a welcome email and a checklist with `due_days`. Text is rendered by
  the follow-ups sandbox: an unknown field is refused, never blanked. Add a template by adding a file.
* **Welcome email.** Drafted pending into the outbox. A person may edit it, must approve it, and only then does
  `outbox.send_approved` send it through the P4 sender. Without an approval the database refuses the send.
* **Once per deal.** `onboardings` is unique per deal; a re-trigger finds it and does nothing.

## The outbox

`outbox.py` (and `asp-outbox`): pending -> approved -> sent (or cancelled), the text frozen after approval, a send refused
without an approver and a message id. When the mail server fails, the attempt and error are recorded, a task is opened,
and the message stays approved for the next `send`. An invoice email also needs its invoice approved, in the database.

## When a workflow fails

The runner records the failed step and its error on the run (`workflow_runs.status = 'failed'`, `error`, `steps`), and an
output failure rolls back everything the output wrote, including the invoice number. The stage change was committed
before any run began and is not touched. After the cause is fixed, `workflows.engine.requeue(conn, run_id)` runs it again.
