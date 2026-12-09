# Proposal generation

A proposal is a Markdown template with slots. The model writes only the slots that are marked `ai`, only from the
verified fields of the deal, and every figure in the finished text must trace to one of those fields or be flagged.
The result is a draft in a review queue. Nothing is exported or sent until a person approves it.

## Template

`src/ai_sales_pipeline/proposals/templates/standard.md`: a TOML front matter between `+++` lines declares the slots,
then the Markdown body uses plain `{{ slot }}` placeholders (rendered with Jinja2).

| Slot kind | Filled from |
|-----------|-------------|
| `field` | one source field, copied as written |
| `constant` | the template's own `[constants]` |
| `ai` | written by the model from the fields it `needs` (all must exist) and `uses` (optional) |

A template is refused at load when its text holds any figure, anything other than plain placeholders, or a slot that
is declared and not used (or the reverse). Figures can only enter through a slot.

## Sources

`deal.title`, `deal.client`, `deal.contact`, `deal.value`, `deal.expected_close` from the CRM, and
`facts.scope`, `facts.deliverables`, `facts.budget`, `facts.dates.kickoff`, `facts.dates.deadline`,
`facts.decision_makers`, `facts.constraints` from `deal_facts` (the merge of the fields extracted from the client's
documents, see [document intelligence](documents.md)). Nothing else is a source.

## What the model sees and returns

One call per proposal, only for the `ai` slots whose required sources exist. Each slot carries its instruction and its
own source fields as JSON strings (untrusted data). The model returns
`{"slots": {"<name>": {"text": ..., "sources": [ids]}}}`.

## Checks after the model

- A slot whose required source does not exist is not sent to the model and shows `[[MISSING: ...]]`.
- A slot with no valid source cited is dropped (its text is kept in the slot record, not in the body) and shows `[[MISSING: ...]]`.
- Every figure in a kept slot (digit numbers, amounts, ISO and written dates, month and year, spelled counts from two up)
  must be contained in a cited source; otherwise it is wrapped as `[[UNVERIFIED: <figure>]]`. A figure the patterns
  cannot read (`.5`, `1.2.3`) counts as untraced unless the same text is in a cited source. Derived values (sums,
  durations, splits) are flagged on purpose. Two derivations are allowed: the year of a source date, and the number
  of items in a source list.
- Text from documents and from the model is escaped until no `[[` or `]]` remains, and the finished body is checked:
  every marker in it must be one the code wrote itself, otherwise assembly fails.

Names, products and promises are not traced: the tracer covers figures only. The bench measures the stakeholder and
constraint slots against the ground truth instead.

## Review queue

`proposals.status`: `draft` -> `approved` | `rejected`; `approved` -> `sent`. The rules live in the database
(`0006_proposals.sql`) as well as in `proposals/review_queue.py`:

- a proposal is created as a draft; no other transition exists;
- approving needs a reviewer; text that still holds a `[[MISSING]]` or `[[UNVERIFIED]]` flag needs `flags_acknowledged`;
- changing the text of a draft clears the acknowledgement, also inside the update that approves it;
- text, title, slots, value, flags and sources cannot change after the draft stage, even in an update that changes the status;
- `export_proposal` and `mark_sent` refuse anything not approved. Sending email belongs to the follow-ups milestone.

Editing a draft re-traces the new text against the stored sources, so a figure a reviewer types is flagged too.

## Use

```
asp-proposals request --deal <uuid>      # then asp-worker (or any Runner) picks the run up
asp-proposals queue
asp-proposals approve <id> --reviewer NAME [--acknowledge-flags]
asp-proposals export <id> --format pdf --out proposal.pdf
```

PDF uses the built-in Helvetica font, so characters outside Latin-1 are replaced with `?` (the euro sign becomes `EUR`).

## Bench

`asp-bench-proposals` writes the deal fields that the seeded documents reveal into `deal_facts`, generates a draft for each
deal through the real workflow, and scores the stored drafts: slot accuracy (a slot with a source must hold the
required content, a slot without one must be a flag) and an independent count of figures in the finished body that the
deal's ground truth does not contain. See [held-out report](eval/proposals-report-heldout.md) and
[tuning-set report](eval/proposals-report.md).
