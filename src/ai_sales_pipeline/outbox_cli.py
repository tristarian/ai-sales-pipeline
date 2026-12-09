"""``asp-outbox``: email waiting for a person (invoice emails, welcome emails).

    asp-outbox list [--status pending|approved|sent|cancelled|all]
    asp-outbox show <id>
    asp-outbox edit <id> --by NAME --subject TEXT --body TEXT     (pending only)
    asp-outbox approve <id> --by NAME
    asp-outbox cancel <id> --by NAME
    asp-outbox send                                              (needs ASP_SMTP_HOST and ASP_SMTP_FROM; sends approved only)
"""

from __future__ import annotations

import argparse
import os
import sys

import psycopg

from . import outbox
from .followups.mail import SmtpConfig, SmtpSender


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The outbox: approve, then send.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--status", default="pending")
    sh = sub.add_parser("show")
    sh.add_argument("id")
    ed = sub.add_parser("edit")
    ed.add_argument("id")
    ed.add_argument("--by", required=True)
    ed.add_argument("--subject", required=True)
    ed.add_argument("--body", required=True)
    for name in ("approve", "cancel"):
        p = sub.add_parser(name)
        p.add_argument("id")
        p.add_argument("--by", required=True)
    sub.add_parser("send")
    args = ap.parse_args(argv)
    dsn = os.environ.get("ASP_DATABASE_URL", "")
    if not dsn:
        print("error: set ASP_DATABASE_URL to a postgresql:// URL", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            if args.cmd == "list":
                for m in outbox.list_messages(conn, None if args.status == "all" else args.status):
                    print(f"{m['id']}  {m['kind']:<7} {m['status']:<9} to {m['to_email']}  {m['subject']}")
            elif args.cmd == "show":
                m = outbox.get(conn, args.id)
                print(f"{m['kind']} [{m['status']}] to {m['to_email']}\nSubject: {m['subject']}\n\n{m['body']}")
            elif args.cmd == "edit":
                outbox.edit_message(conn, args.id, args.subject, args.body, args.by)
                print("edited")
            elif args.cmd == "approve":
                outbox.approve_message(conn, args.id, args.by)
                print("approved")
            elif args.cmd == "cancel":
                outbox.cancel_message(conn, args.id, args.by)
                print("cancelled")
            elif args.cmd == "send":
                cfg = SmtpConfig.from_env()
                if cfg is None:
                    print("error: set ASP_SMTP_HOST (and ASP_SMTP_FROM); nothing is sent without a mail server", file=sys.stderr)
                    return 2
                results = outbox.send_approved(conn, SmtpSender(cfg))
                print(f"sent: {sum(r.outcome == 'sent' for r in results)}; failed or blocked: {sum(r.outcome != 'sent' for r in results)}")
                for r in results:
                    if r.outcome != "sent":
                        print(f"  {r.message_id}: {r.outcome}: {r.detail}", file=sys.stderr)
    except (outbox.OutboxError, psycopg.Error) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0
