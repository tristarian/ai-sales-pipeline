"""``asp-proposals``: request a draft, list the review queue, approve or reject, export.

    asp-proposals request --deal <uuid> [--template standard]     (then run asp-worker)
    asp-proposals queue [--status draft|approved|rejected|sent|all]
    asp-proposals show <id>
    asp-proposals approve <id> --reviewer NAME [--acknowledge-flags] [--note TEXT]
    asp-proposals reject <id> --reviewer NAME [--note TEXT]
    asp-proposals export <id> --format pdf|docx --out FILE
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg

from ..workflows import default_registry
from . import ProposalError, review_queue
from .export import export_proposal


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Proposal drafts and the review queue.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("request")
    r.add_argument("--deal", required=True)
    r.add_argument("--template", default="standard")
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
    e.add_argument("--format", choices=["pdf", "docx"], required=True)
    e.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    dsn = os.environ.get("ASP_DATABASE_URL", "")
    if not dsn:
        print("error: set ASP_DATABASE_URL to a postgresql:// URL", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            if args.cmd == "request":
                print(f"queued run {review_queue.request_proposal(conn, default_registry(), args.deal, args.template)}")
            elif args.cmd == "queue":
                for p in review_queue.list_queue(conn, None if args.status == "all" else args.status):
                    print(f"{p['id']}  {p['status']:<8}  {review_queue.open_flags(p['body'])} flag(s)  {p['title']}")
            elif args.cmd == "show":
                p = review_queue.get(conn, args.id)
                print(f"{p['title']} [{p['status']}] flags open: {review_queue.open_flags(p['body'])}\n\n{p['body']}")
            elif args.cmd == "approve":
                p = review_queue.approve(conn, args.id, args.reviewer, acknowledge_flags=args.acknowledge_flags, note=args.note)
                print(f"approved {p['id']}")
            elif args.cmd == "reject":
                p = review_queue.reject(conn, args.id, args.reviewer, args.note)
                print(f"rejected {p['id']}")
            elif args.cmd == "export":
                args.out.write_bytes(export_proposal(conn, args.id, args.format))
                print(f"wrote {args.out}")
    except ProposalError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
