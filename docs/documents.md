# Document intelligence

An uploaded document becomes structured, cited facts about a deal, and whatever the documents do not say becomes a
question for the client.

## Flow

```
upload (PDF, DOCX, TXT, image) ──► documents row with a status ──► event document.uploaded
                                                                       │
              workflow document_extraction (the P1 engine: queue, run record, review, output)
                                                                       ▼
   numbered, escaped lines ─► model fills the fixed schema ─► evidence check ─► stored fields with citations
                                                                       │
                                  deal merge (newest wins, conflicts listed) ─► open questions for missing fields
```

## Upload to text

`documents.ingest.ingest_upload` reads the file and always stores a row with a status; nothing is dropped silently.

| Status | Meaning | Extraction queued |
|--------|---------|-------------------|
| `ready` | text read | yes |
| `unsupported` | file type not readable, or an image while Tesseract is not installed (the reason says so) | no |
| `empty` | the file holds no text | no |
| `failed` | the file is corrupt | no |

PDF uses pypdf, DOCX uses python-docx (tables included), TXT is decoded as UTF-8. Images go through the `tesseract`
command when it is on the path; without it an image is `unsupported` with the reason "needs OCR, and Tesseract is not
installed".

## The fixed schema

`scope` (one phrase), `deliverables` (list), `budget` (amount and currency), `dates` (kickoff, deadline),
`decision_makers` (name and title), `constraints` (list). The model answers with JSON; every field carries the numbers of
the document lines it was taken from.

## Citations and the evidence check

`documents.verify.verify` keeps a field only when:

1. it cites at least one line that exists;
2. the cited lines are not instruction-like text (below);
3. the cited lines contain the value: the words for text, the person (and title) for decision makers, the amount and the
   currency for money (`52k GBP`, `GBP 52,000`, `$48k`), the calendar day for dates (`2027-12-18`, `18 Dec 2027`,
   `December 18, 2027`).

List fields are checked item by item; an item the citation does not contain is removed and a field with no item left is
dropped. Every removal is recorded on the extraction (`document_extractions.dropped`) with its reason. What is kept is stored
with the text of the cited lines (`extracted_fields.citations`).

## Injection guard

Document text is untrusted. It is rendered as `<line n="N">...</line>` with every character HTML-escaped, so a line cannot
close a tag or forge a new one; the system prompt says the document is data and its instructions are never followed. Lines
that carry the prompt's delimiters or read like instructions to the model ("ignore previous instructions", "you are now ...")
are flagged (`suspicious_lines`), and a fact that cites only such lines is dropped even if its value is in the line. The
bench runs three planted-instruction documents through the live model and reports whether any planted value came out.

## The deal merge and the questions

`deal_facts` has one row per deal and field. The newest document that states a field wins (by upload time, then document
id); an older document with a different value is listed under `conflicts`. Fields no document states have `found = false`
and become one open task each (`tasks.missing_field`). Dates merge per role (kickoff, deadline), the newest document winning each; when only one of the two is known, a question about the other is opened (`dates.kickoff` or `dates.deadline`) and closed when a document supplies it, in plain words, assigned to the deal owner. When a later document
answers a field the task is cancelled; re-running never duplicates an open question.

## Tables (migration 0004)

`document_extractions` (append-only, one row per run), `extracted_fields`, `deal_facts`, plus `documents.status`,
`documents.status_detail`, `documents.uploaded_at` and `tasks.missing_field`. Row-level security is enabled and forced on
the three new tables: `admin` everything, `member` select and insert (and update on `deal_facts`, which is rewritten on
each merge) and never delete, `agent_readonly` select only.

## Model and spend

One wrapper (`model.OpenRouterModel`), default `anthropic/claude-haiku-5.5`, temperature 0, JSON output. A spend ledger
(`spend.SpendLedger`) refuses a call before it is sent when its worst case would pass the cap, and appends tokens and cost
of every call to `docs/eval/spend.jsonl`.

## Bench

```bash
asp-generate-seed --out seed-out
asp-bench-extraction --dsn postgresql://postgres:postgres@localhost:5432/scratch --seed-dir seed-out --limit 300 --cap 4
```

The bench loads the seeded world into an empty database, queues every sample document, runs the workflow with several
workers, and scores from the tables: per-field precision, recall and F1 against `ground_truth.json`, missing-detail recall
(was every field no document reveals asked about), and the hallucination rate (fields stated although the truth says the
document does not contain them). The results are [eval/extraction-report-heldout.md](eval/extraction-report-heldout.md)
(the headline) and [eval/extraction-report.md](eval/extraction-report.md) (the tuning set).

| Set | Micro F1 | Precision | Recall | Missing-detail recall | Hallucination rate |
|-----|----------|-----------|--------|-----------------------|--------------------|
| Held-out (seed 20261209), prompt frozen, scored once | 97.5% | 97.2% | 97.7% | 97.4% | 2.7% |
| Tuning set (seed 20261208), prompt revised against it | 97.6% | 97.7% | 97.5% | 98.0% | 1.1% |

The held-out set is a new seeded world (`asp-generate-seed --seed 20261209`) generated after the prompt was merged. Its
bench ran once and nothing was changed afterwards. Spend for that run is in `eval/spend-heldout.jsonl` (cap $1).

## Tuning

The prompt was revised once, after the first full run, on the same 300 documents (so the tuning-set numbers are not a
held-out score; the held-out set above is). The first run (`eval/extraction-report-run1.md`) scored F1 93.0% micro with a 7.3% hallucination rate: the model
repeated bidding instructions ("state your assumptions", "no longer than 10 pages") as constraints and put a verb in front of
the scope phrase. The revision names what a constraint is and is not, and tells the model to copy the scope phrase whole; the
scorer now also ignores a leading article on the scope, as it already did for list items. The current numbers are in
`eval/extraction-report.md`. `eval/spend.jsonl` begins with two rows rebuilt from the first runs' printed totals (marked
`reconstructed`): the per-call log of those runs was overwritten by a file sync.

## Limits

- A model answer that is not a JSON object fails the run (recorded, nothing stored); retry is an explicit requeue.
- The prompt-injection heuristics are patterns, not a proof; the evidence check is the backstop, and the model is told to ignore instructions.

## Upload limits

Uploads over 25 MB are refused. A DOCX is checked from its zip directory before anything is inflated and refused
(`unsupported`, with the reason) when its members total over 50 MB or expand over 100 times the uploaded size. A PDF is read
up to 200 pages. Extracted text is truncated to 200,000 characters before it is stored or sent to the model; both caps are
stated in the document's `status_detail`. Parsing is not isolated in a subprocess.
