# Follow-ups

A follow-up sequence is a short series of emails to one contact about one deal (day 0, 3 and 7 by default). It sends
through SMTP, ends when the contact replies or the deal moves on, and never sends a step nobody approved.

## Life of a sequence

1. `asp-followups start --contact <id> --deal <id> --by NAME` renders the templates in
   `followups/templates.py` into three **pending** steps with fixed send times (start + 0, 3, 7 days). The contact
   needs an email address, the deal may not be won or lost, and a contact is in at most one live sequence.
2. A person reads the steps and approves them (`asp-followups approve <sequence> --by NAME`, or `edit_step` first).
   The text of an approved step is frozen.
3. `asp-followups tick` (run it from cron every few minutes) does three things in order: read the mailbox for replies,
   send the next due step of each active sequence, fire reminders that came due.
4. After the last step is sent the sequence is `completed`.

Templates are plain text with `{{ contact.first_name }}`-style fields, rendered in a sandbox. An unknown field is
refused, not blanked, and a subject with a line break is refused. **No model writes any copy here.** If a later
milestone lets a model draft step text, it must go through the same rules as proposals (every figure traced to a stored
source or flagged, a person approves) before it can reach a step.

## What stops or pauses a sequence

| Event | Result | Where it is enforced |
|-------|--------|----------------------|
| The contact replies | sequence `stopped` (reason names the sender), open steps cancelled, a task "read it and respond" opened, the reply logged as an inbound email activity | `sequences.poll_replies` |
| Out-of-office or bounce (Auto-Submitted, Precedence, mailer-daemon, "Automatic reply" subjects) | logged, sequence keeps going | `mail.parse_inbound` |
| The deal changes stage | sequence `stopped`, open steps cancelled | a trigger on `deals` (and checked again at send time) |
| SMTP down or refuses the message | the attempt and error are recorded, the sequence is **paused**, a task is opened, the step stays approved and is retried after `resume`; no step is skipped | `sequences._send_one` |
| The mailbox cannot be read | nothing is sent in that tick (a reply might be waiting) and the failure is logged | `sequences.tick` |
| A person stops or pauses it | as asked, logged | `stop_sequence`, `pause_sequence` |

A reply is matched first by the `In-Reply-To` / `References` headers against the message ids of the mail we sent, then by
the sender address against the contact's email. Reply detection uses IMAP polling (not a webhook): it needs only a
mailbox, and the same code is tested against a small local IMAP server.

## Approval gate

The database refuses `pending -> sent`, a send without an approver on record, a send from a sequence that is not
active, and an edit to a step that left pending (migration 0007), so a direct SQL update cannot skip approval either.
A step may carry a proposal from the review queue: it is held until that proposal is approved, goes out as a PDF
attachment, and the proposal is then marked sent (the gate P3 left for this milestone).

Sending is at-least-once: if the process dies between the SMTP server accepting a message and the database commit, that
one step is sent again on the next tick.

## Tasks and reminders

`followups/tasks.py`: create, complete, cancel, list open tasks (optionally due by a day), and `due_reminders`, which
returns each reminder once. Every change is written to the activity log. Failures above open tasks automatically.

## Calendar

`asp-followups calendar --ics <url>` reads an ICS feed and logs each meeting as a `meeting` activity on the contact and
the contact's newest open deal, when an attendee or the organizer is a contact. The same event is logged once. A feed
that is down, answers an error, or is not a calendar is reported (exit 1) and logged as a failed sync, and nothing is
written. One unreadable event is skipped and counted. Cancelled events are skipped; recurring events are logged as
their first occurrence only. The stored source is a hash of the feed URL, because private feed URLs are secrets.

`asp-followups calendar --google` is **off** unless `ASP_GOOGLE_CALENDAR_ENABLED=1`; when off it makes no request. When
on it reads events with the bearer token in `ASP_GOOGLE_CALENDAR_TOKEN` (obtaining that token is outside this tool).

## Settings

| Variable | Meaning |
|----------|---------|
| `ASP_SMTP_HOST`, `ASP_SMTP_PORT` (587), `ASP_SMTP_USERNAME`, `ASP_SMTP_PASSWORD`, `ASP_SMTP_STARTTLS` (1), `ASP_SMTP_FROM` | outgoing mail |
| `ASP_IMAP_HOST`, `ASP_IMAP_PORT` (993), `ASP_IMAP_USERNAME`, `ASP_IMAP_PASSWORD`, `ASP_IMAP_SSL` (1), `ASP_IMAP_FOLDER` (INBOX) | reply detection; `tick` refuses to run without it |
| `ASP_GOOGLE_CALENDAR_ENABLED` (off), `ASP_GOOGLE_CALENDAR_TOKEN`, `ASP_GOOGLE_CALENDAR_ID` (primary) | optional Google path |

## Tests

`tests/mailservers.py` holds a local SMTP catcher (aiosmtpd) and a small IMAP server; no real mail is sent.
`tests/test_followups_pure.py` covers templates, the mail edges and ICS parsing without a database;
`tests/test_followups_live.py` covers the sequence rules, replies, stage changes, SMTP down, tasks, calendar sync and
row-level security against Postgres.
