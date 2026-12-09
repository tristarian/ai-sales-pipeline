"""``asp-followups``: sequences, tasks, reminders and calendar sync.

    asp-followups start --contact <uuid> [--deal <uuid>] [--name TEXT] --by NAME [--proposal <uuid>]
    asp-followups show <sequence>
    asp-followups approve <sequence> --by NAME            approve every pending step as written
    asp-followups pause|resume|stop <sequence> --by NAME [--reason TEXT]
    asp-followups tick [--now ISO]                        read replies, send what is due, fire reminders
    asp-followups task add --title T [--due YYYY-MM-DD] [--remind ISO] [--deal U] [--contact U] --by NAME
    asp-followups task list [--due-by YYYY-MM-DD] | done <id> --by NAME
    asp-followups calendar --ics URL | --google

Mail settings come from ASP_SMTP_* and ASP_IMAP_* (see docs/followups.md); the database from ASP_DATABASE_URL.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime

import psycopg

from . import FollowupError, calendar, sequences, tasks
from .mail import ImapConfig, ImapReplyChecker, SmtpConfig, SmtpSender


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Follow-up sequences, tasks, reminders and calendar sync.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--contact", required=True)
    s.add_argument("--deal")
    s.add_argument("--name", default="Follow-up")
    s.add_argument("--by", required=True)
    s.add_argument("--proposal")
    sh = sub.add_parser("show")
    sh.add_argument("sequence")
    for name in ("approve", "pause", "resume", "stop"):
        p = sub.add_parser(name)
        p.add_argument("sequence")
        p.add_argument("--by", required=True)
        p.add_argument("--reason", default="")
    t = sub.add_parser("tick")
    t.add_argument("--now")
    tk = sub.add_parser("task")
    tsub = tk.add_subparsers(dest="task_cmd", required=True)
    ta = tsub.add_parser("add")
    ta.add_argument("--title", required=True)
    ta.add_argument("--due")
    ta.add_argument("--remind")
    ta.add_argument("--deal")
    ta.add_argument("--contact")
    ta.add_argument("--by", required=True)
    tl = tsub.add_parser("list")
    tl.add_argument("--due-by")
    td = tsub.add_parser("done")
    td.add_argument("id")
    td.add_argument("--by", required=True)
    c = sub.add_parser("calendar")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--ics")
    g.add_argument("--google", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    dsn = os.environ.get("ASP_DATABASE_URL", "")
    if not dsn:
        print("error: set ASP_DATABASE_URL to a postgresql:// URL", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            return _run(conn, args)
    except FollowupError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


def _run(conn: psycopg.Connection, a: argparse.Namespace) -> int:
    if a.cmd == "start":
        print(f"started sequence {sequences.start_sequence(conn, name=a.name, contact_id=a.contact, deal_id=a.deal, started_by=a.by, proposal_id=a.proposal)}")
    elif a.cmd == "show":
        row = conn.execute("select name, status, coalesce(stop_reason, paused_reason, '') from sequences where id = %s", (a.sequence,)).fetchone()
        if row is None:
            raise FollowupError(f"sequence {a.sequence} not found")
        print(f"{row[0]} [{row[1]}] {row[2]}")
        for r in conn.execute("select position, day_offset, status, due_at, subject, coalesce(last_error, '') from sequence_steps "
                              "where sequence_id = %s order by position", (a.sequence,)):
            print(f"  {r[0]}. day {r[1]:<2} {r[2]:<9} due {r[3]:%Y-%m-%d %H:%M}  {r[4]}  {r[5]}")
    elif a.cmd == "approve":
        print(f"approved {sequences.approve_sequence(conn, a.sequence, a.by)} step(s)")
    elif a.cmd == "pause":
        sequences.pause_sequence(conn, a.sequence, a.by, a.reason or "paused by a person")
        print("paused")
    elif a.cmd == "resume":
        sequences.resume_sequence(conn, a.sequence, a.by)
        print("resumed")
    elif a.cmd == "stop":
        sequences.stop_sequence(conn, a.sequence, a.by, a.reason or "stopped by a person")
        print("stopped")
    elif a.cmd == "tick":
        smtp, imap = SmtpConfig.from_env(), ImapConfig.from_env()
        if smtp is None or imap is None:
            print("error: set ASP_SMTP_HOST (and ASP_SMTP_FROM) and ASP_IMAP_HOST; follow-ups are not sent without a way to see replies", file=sys.stderr)
            return 2
        res = sequences.tick(conn, SmtpSender(smtp), ImapReplyChecker(imap), datetime.fromisoformat(a.now) if a.now else None)
        print(f"replies stopping a sequence: {res.replies_matched}; sent: {res.sent}; reminders: {len(res.reminders)}")
        for r in res.results:
            print(f"  step {r.step_id}: {r.outcome} {r.detail}")
        for r in res.reminders:
            print(f"  reminder: {r['title']}")
        if res.reply_check_error:
            print(f"  reply check failed, nothing sent: {res.reply_check_error}", file=sys.stderr)
            return 1
        return 1 if any(r.outcome == "failed" for r in res.results) else 0
    elif a.cmd == "task":
        if a.task_cmd == "add":
            tid = tasks.create_task(conn, title=a.title, actor=a.by, due_date=date.fromisoformat(a.due) if a.due else None,
                                    remind_at=datetime.fromisoformat(a.remind) if a.remind else None, deal_id=a.deal, contact_id=a.contact)
            print(f"task {tid}")
        elif a.task_cmd == "list":
            for t in tasks.open_tasks(conn, date.fromisoformat(a.due_by) if a.due_by else None):
                print(f"{t['id']}  due {t['due_date'] or '-'}  {t['title']}")
        else:
            tasks.complete_task(conn, a.id, a.by)
            print("done")
    elif a.cmd == "calendar":
        res = calendar.sync_ics(conn, a.ics) if a.ics else calendar.sync_google(conn, calendar.GoogleConfig.from_env())
        if not res.ok:
            print(f"calendar sync failed: {res.error}", file=sys.stderr)
            return 1
        print(f"meetings logged: {res.created}; not matched to a contact: {res.unmatched}; unreadable events skipped: {res.skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
