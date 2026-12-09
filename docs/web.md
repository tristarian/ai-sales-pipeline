# Screens

FastAPI, Jinja2 templates and HTMX, served by uvicorn. No single-page-app framework; the only scripts are `htmx.min.js` and a
small `app.js` (board drag, citation pop-ups, the flag acknowledgement box). Icons are inline SVG (Lucide, ISC licence).

## Run it

```
pip install -e .
export ASP_DATABASE_URL=postgresql://...      # the login must be allowed to SET ROLE admin and member
export ASP_SECRET_KEY=$(python -c 'from ai_sales_pipeline.web.app import secret_key; print(secret_key())')
export ASP_ADMIN_PASSWORD=...                 # optional: the shared admin sign-in (user name "admin"); plain text or an argon2 hash
asp-migrate
ASP_NEW_PASSWORD=... asp-web add-user --email you@example.com --name "Your Name" --role member
asp-web serve --port 8000
```

The app refuses to start without `ASP_SECRET_KEY` (at least 32 characters). Other settings:

| Variable | Meaning |
|----------|---------|
| `ASP_COOKIE_SECURE` | `1` (default) marks the session cookie Secure; set `0` only for plain-http local use |
| `ASP_TIMEZONE` | zone the pages show times in (default `UTC`) |
| `ASP_SPEND_LOG` / `ASP_SPEND_BUDGET_USD` | the model spend log (JSON lines) and the monthly budget the Admin page reads; "Not configured" when absent |
| `ASP_SMTP_HOST`, `ASP_IMAP_HOST`, `ASP_GOOGLE_CALENDAR_ENABLED` | the Admin page's Connections read the same settings the mail and calendar code reads |
| `ASP_TRUSTED_PROXY` | `1` only behind a proxy you run: the last `X-Forwarded-For` entry is then taken as the client address (default off) |

## What each screen calls

| Screen | Calls (no second copy of any rule) |
|--------|------------------------------------|
| Board | a drag runs `update deals set stage` (the database triggers stop the deal's sequences and log the change) and then `emit_pending_stage_changes`, which queues the won-deal workflows; `asp-worker` runs them |
| Deal | reads activities, `deal_facts` with their citations, open `missing_field` tasks, documents |
| Proposal review | `review_queue.approve` / `reject`, `export_proposal` (refused before approval) |
| Sequences | `sequences.approve_step` |
| Admin | users table, the workflow registry and its last runs, the spend log, mail and calendar settings |

Every database call runs as the signed-in person's role (`admin` or `member`), so row-level security applies. Accounts live in
`users` (migration 0010): argon2 hashes, readable only by the admin role.

## Sign-in and sessions

A session is a signed cookie holding the account id, a CSRF token and a fingerprint of the credential; a changed or removed
password ends the session on the next request. Every POST needs the CSRF token (form field or `X-CSRF-Token`). Sign-in attempts
are counted before the password is checked, per client address (hard limit), per account and address (one try per few seconds
once over), and per account across all addresses (a growing delay, never a lockout). IPv6 counts by /64.

## Sample data

`asp-web load-sample` (with `ASP_SAMPLE_PASSWORD`, and `--spend-log` for a spend file) loads the small dataset the screenshots in
`docs/screenshots/` were taken from.
