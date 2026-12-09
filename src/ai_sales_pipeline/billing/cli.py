"""``asp-invoices``: the invoice review queue.

    asp-invoices queue [--status draft|approved|rejected|sent|all]
    asp-invoices show <id>
    asp-invoices approve <id> --reviewer NAME [--acknowledge-flags] [--note TEXT]
    asp-invoices reject <id> --reviewer NAME [--note TEXT]
    asp-invoices export <id> --out FILE.pdf        (approved invoices only)
    asp-invoices email <id> --by NAME              (queues the email; approve and send it with asp-outbox)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg

from . import BillingError, queue
from .mailing import queue_invoice_email


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Invoice drafts and the review queue.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("queue")
    q.add_argument("--status", default="draft")
    s = sub.add_parser("show")
    s.add_argument("id")
    a = sub.add_parser("approve")
    a.add_argument("id")
    a.add_argument("--reviewer", required=True)
    a.add_argument("--acknowledge-flags", action="store_true")
    a.add_argument("--note")
    j = sub.add_parser("reject")
    j.add_argument("id")
    j.add_argument("--reviewer", required=True)
    j.add_argument("--note")
    e = sub.add_parser("export")
    e.add_argument("id")
    e.add_argument("--out", type=Path, required=True)
    m = sub.add_parser("email")
    m.add_argument("id")
    m.add_argument("--by", required=True)
    args = ap.parse_args(argv)
    dsn = os.environ.get("ASP_DATABASE_URL", "")
    if not dsn:
        print("error: set ASP_DATABASE_URL to a postgresql:// URL", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            if args.cmd == "queue":
                for i in queue.list_queue(conn, None if args.status == "all" else args.status):
                    print(f"{i['id']}  {i['number']}  {i['status']:<8}  {i['total']} {i['currency']}  {queue.open_flags(i['body'])} flag(s)")
            elif args.cmd == "show":
                i = queue.get(conn, args.id)
                print(f"{i['number']} [{i['status']}] due {i['due_date']}\n\n{i['body']}")
            elif args.cmd == "approve":
                i = queue.approve(conn, args.id, args.reviewer, acknowledge_flags=args.acknowledge_flags, note=args.note)
                print(f"approved {i['number']}")
            elif args.cmd == "reject":
                i = queue.reject(conn, args.id, args.reviewer, args.note)
                print(f"rejected {i['number']}")
            elif args.cmd == "export":
                args.out.write_bytes(queue.export_invoice(conn, args.id, "pdf"))
                print(f"wrote {args.out}")
            elif args.cmd == "email":
                print(f"queued message {queue_invoice_email(conn, args.id, args.by)} (pending: approve it with asp-outbox)")
    except BillingError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0
