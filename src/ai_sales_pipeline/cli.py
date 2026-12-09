"""Command-line entry points: ``asp-migrate`` and ``asp-worker``."""

from __future__ import annotations

import argparse
import os
import sys
import time

from .db import migrate
from .model import ModelClient, model_from_env


def _dsn() -> str:
    dsn = os.environ.get("ASP_DATABASE_URL", "")
    if not dsn:
        print("error: set ASP_DATABASE_URL to a postgresql:// URL", file=sys.stderr)
        raise SystemExit(2)
    return dsn


def migrate_main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description="Apply pending schema migrations.").parse_args(argv)
    applied = migrate(_dsn())
    print("applied: " + ", ".join(applied) if applied else "schema is up to date")
    return 0


def worker_main(argv: list[str] | None = None, model: ModelClient | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run queued workflow runs.")
    ap.add_argument("--once", action="store_true", help="drain the queue once and exit")
    ap.add_argument("--poll-seconds", type=float, default=2.0)
    args = ap.parse_args(argv)
    from .workflows import default_registry
    from .workflows.engine import emit_pending_stage_changes
    from .workflows.runner import Runner
    import psycopg

    dsn = _dsn()
    registry = default_registry()
    runner = Runner(dsn, registry, model or model_from_env())
    while True:
        with psycopg.connect(dsn, autocommit=True) as conn:
            emit_pending_stage_changes(conn, registry)
        results = runner.run_until_empty()
        if results or args.once:
            counts: dict[str, int] = {}
            for r in results:
                counts[r.status] = counts.get(r.status, 0) + 1
            print("runs: " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())) if counts else "runs: none")
        if args.once:
            return 0
        time.sleep(args.poll_seconds)
