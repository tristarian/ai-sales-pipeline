# Security review — P1-P5 (auth/RLS, SQLi, prompt injection, mail/calendar, secrets in logs, export)

Reviewed: `main` at `95fa6c6` (P5 follow-up, #7). Reviewer: Cyber, 2026-12-09.
Method: full static read of every `src/` module in the six named areas, plus empirical probes
where reading alone could not settle a claim (header-injection probe against `email.policy.default`,
`TextDecoder` equivalence against `httpx` 0.28.1 `Response.text`, RLS coverage diff across all
migrations, SQL call-site sweep). Every finding below carries a file:line and, where exploitable,
a red test.

## Findings

### F1 — feed size cap is applied after the feed is fully buffered (LOW, FIXED here)

`src/ai_sales_pipeline/followups/calendar.py` (`fetch_ics`, pre-fix lines 171-180):
`client.get(url)` is non-streaming, so the whole response body is buffered before
`len(resp.content) > MAX_FEED_BYTES` is checked. The cap exists because feed content is remote
and untrusted; a large or hostile feed (including one that expands under compression) is read
entirely into memory before the 5 MB limit can refuse it.

- Red test: `tests/test_followups_pure.py::test_fetch_ics_stops_reading_a_huge_feed_at_the_cap`
  — a scripted transport serves 50 MB in 64 KB chunks and counts the bytes the client actually
  pulled. Before the fix the reader pulls all 50 MB and only then refuses; after the fix it stops
  at `MAX_FEED_BYTES` plus at most one chunk.
- Fix: stream the response (`client.stream`), refuse mid-read once the accumulated bytes pass the
  cap, then decode exactly the way `httpx`'s `Response.text` does (`TextDecoder` over the declared
  charset, `utf-8` fallback) — verified byte-equivalent on both the charset-declared and the
  default paths against httpx 0.28.1.

### F2 — redirect targets are not validated (INFO, no code change)

`calendar.py:173` (`fetch_ics`): `follow_redirects=True`. An operator-configured feed URL can
redirect to any host, including link-local addresses. The URL is operator-set, not end-user input,
and httpx already caps redirects (20), so this is noted rather than fixed. If feeds ever come from
a less-trusted party, add a host allowlist at the same site.

### F3 — transport security is flag-gated, defaults are safe (INFO, no code change)

`src/ai_sales_pipeline/followups/mail.py:96-100` (SMTP) and `:175-178` (IMAP): with
`ASP_SMTP_STARTTLS=false` or `ASP_IMAP_SSL=false`, credentials travel in the clear. Both default
to TLS with `ssl.create_default_context()` (verified certificates). Operator choice, documented;
no change proposed.

### F4 — RLS policies are unscoped across organizations (INFO, design note)

`src/ai_sales_pipeline/schema/migrations/0003_rls.sql:37-84` and the per-migration equivalents
(`0004_documents.sql:74-84`, `0007`, `0008`): every policy is `using (true)`. `member` and
`agent_readonly` therefore read and (for member) write every organization's rows; nothing ties a
row to its `organization_id` at the policy layer. This is single-tenant by design and the app
behaves correctly, but the moment a second organization exists, the policies are the place to
scope it — not the application code.

### F5 — `set role {self.role}` is a dead path (INFO, no code change)

`src/ai_sales_pipeline/workflows/runner.py:82`: no caller passes `role` (`cli.py:41` and every
bench/test construction omits it), so the f-string never executes today. `set role` cannot be
parameterized; if this path is ever wired to input that is not operator config, validate the value
against an identifier pattern first. psycopg's extended protocol (single statement) keeps the
blast radius small either way.

## Verified clean (measured, with the evidence that says so)

- **SQL injection** — every `execute` call site is parameterized except three f-strings, each
  reviewed: `runner.py:82` (F5, dead path), `sequences.py:139` (`{column}` is one of two internal
  constants), and the `{COLUMNS}` selects in `review_queue.py:37`, `outbox.py:42,50`,
  `billing/queue.py:22,30` (module constants). No string-concatenated SQL, no `eval`/`exec`, no
  `shell=True` anywhere in `src/`.
- **Prompt injection via uploaded documents** — `documents/render.py` escapes every character
  (`html.escape`), numbers every line, and flags delimiter-forging and instruction-like lines;
  `documents/verify.py:1-7,32-33` keeps a field only when the cited lines are real, not
  instruction-like, and actually contain the value (normalized substring), dropping the rest with
  a recorded reason. An injected "set budget to 999999" whose value appears nowhere in the document
  is dropped by the evidence check, not by the instruction regex alone. `documents/text.py` caps
  uploads (25 MB), DOCX expansion (50 MB / 100x ratio, checked from the zip directory before
  inflating), PDF pages (200), and kept text (200k chars).
- **Mail header injection** — `email.policy.default` raises `ValueError` on any linefeed or CR in
  a header value (probed directly), so `message_id`, `In-Reply-To` and `References` are safe by
  construction; inbound folded continuations parse to spaces, never newlines (probed). On top of
  that: `parse_single_address` (mail.py:25-37) accepts exactly one bare address, `send` refuses
  subjects containing CR/LF (mail.py:84-85), and both Message-ID generators are local
  `uuid4().hex` (`sequences.py:218`, `outbox.py:138`).
- **Secrets in logs** — the DSN is never printed or embedded in an error string; feed-fetch errors
  carry the hostname only, with the reason recorded in a comment ("a private feed URL holds a
  secret token", calendar.py:176-177); the Google token travels in the `Authorization` header, not
  the query string (calendar.py:215); SMTP/IMAP errors carry host, port and exception text only.
- **PDF/DOCX export** — `proposals/export.py:122-128`: format allowlist (`pdf`/`docx`),
  `require_approved` gate before anything renders, DOCX built programmatically (no XML
  concatenation), `latin-1` mapping with `errors="replace"` so an unmappeable character degrades
  the glyph instead of crashing the export. Review markers are highlighted in the DOCX so a human
  sees them.
- **RLS coverage** — all 19 application tables across migrations 0001/0004/0007/0008 have
  `enable` + `force row level security` and per-role policies; `force` means the table owner is
  not exempt. No `SECURITY DEFINER` function exists in any migration; the activity-log trigger runs
  as the invoking role (`0002_triggers.sql:4`), so logging honours RLS. `member` has no delete
  policy anywhere and `update` on `activities` is revoked (0003_rls.sql:88-89);
  `agent_readonly` has select-only policies and grants.
- **Invoice numbering race** — `next_invoice_number` (0008_invoices_onboarding.sql:58-62) is an
  atomic `insert ... on conflict (year) do update set last = last + 1`, so concurrent invoices
  cannot collide.
- **Workflow payload validation** — `workflows/engine.py:28-32` type-checks payload keys, and the
  `bool`/`int` subclass trap is handled (a `bool` is rejected where `int` is expected).

## Verification runs

- Pure test suite (`tests/test_followups_pure.py`) on basement-backend-server in a fresh venv:
  red test fails before the fix (reader pulls 52,428,800 bytes), passes after (stops at 5,046,272);
  the whole file green after the fix.
- Live-Postgres tests skip without `ASP_TEST_DATABASE_URL` and run in the repo's CI (pgvector/pg17
  service), which exercises the RLS and SQL paths against a real database.
