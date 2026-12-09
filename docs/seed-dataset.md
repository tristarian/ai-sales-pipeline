# The seeded dataset

`asp-generate-seed` (or `seed.generator.generate`) builds a fixed-seed world (seed `20261208`):
86 organisations, 400 contacts, 120 deals over six stages, and 300 documents (RFP-style briefs,
client emails and meeting notes) rendered as PDF, DOCX and TXT. The same seed gives the same
world. Sample domains are `example.com`.

## Files

```
dataset.json        organisations, contacts, deals, document list (no facts)
ground_truth.json   what each document holds, and what it deliberately does not
documents/DOC-0001.pdf ...
```

## Ground truth

Six fields per deal: `scope`, `deliverables`, `budget`, `dates` (kickoff, deadline),
`decision_makers` (name and title; real senior contacts of the deal's organisation) and
`constraints`.

- `deals[DEAL-n]` holds the full truth. A field the client never stated is `null` (withheld).
  `missing` lists every field no document of that deal reveals.
- `documents[DOC-n].facts[field]` has the `value` and the `evidence`: the exact text as it
  appears in the document (for example `$48k`, `14 Mar 2027`). `missing` lists the fields that
  document does not contain. Money and dates are written in mixed styles; `seed.facts` parses
  them back.
- Typos, terse phone-style emails, forwarded chains, questionnaires and tables are added to the
  prose around the facts, never inside the evidence.

Tests (`tests/test_seed.py`) render every document, read the text back from the PDF, DOCX or TXT
file, and assert that every evidence string is present, every field marked missing is absent,
no withheld field is claimed, and `dataset.json` contains no ground truth.
