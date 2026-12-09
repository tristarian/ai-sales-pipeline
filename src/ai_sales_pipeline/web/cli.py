"""``asp-web``: serve the screens, add accounts, load the sample dataset the screens are checked against."""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from .settings import ConfigError, Settings


def _dsn() -> str:
    dsn = os.environ.get("ASP_DATABASE_URL", "")
    if not dsn:
        print("error: set ASP_DATABASE_URL to a postgresql:// URL", file=sys.stderr)
        raise SystemExit(2)
    return dsn


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="asp-web", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the web app with uvicorn")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    u = sub.add_parser("add-user", help="create or update an account (the password is read from ASP_NEW_PASSWORD or asked for)")
    u.add_argument("--email", required=True)
    u.add_argument("--name", required=True)
    u.add_argument("--role", choices=("admin", "member"), default="member")
    ls = sub.add_parser("load-sample", help="load the sample dataset into ASP_DATABASE_URL (accounts need ASP_SAMPLE_PASSWORD)")
    ls.add_argument("--spend-log", default=None, help="also write a sample spend log to this file")
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        from .app import create_app

        try:
            app = create_app(Settings.from_env())
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False, server_header=False)
        return 0
    if args.cmd == "add-user":
        from .accounts import upsert_user

        password = os.environ.get("ASP_NEW_PASSWORD") or getpass.getpass("Password: ")
        try:
            upsert_user(_dsn(), email=args.email, name=args.name, role=args.role, password=password)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"saved {args.email.strip().lower()} as {args.role}")
        return 0
    from .sample import load_sample

    print("loaded:", load_sample(_dsn(), spend_log=args.spend_log))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
