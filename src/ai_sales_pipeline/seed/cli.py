"""``asp-generate-seed``: write the seeded dataset (and optionally load it into Postgres)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .generator import SEED, generate
from .render import write_dataset
from .stats import format_summary, summarize


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the seeded dataset: contacts, deals, documents and ground truth.")
    ap.add_argument("--out", type=Path, default=Path("seed-out"))
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--contacts", type=int, default=400)
    ap.add_argument("--deals", type=int, default=120)
    ap.add_argument("--documents", type=int, default=300)
    ap.add_argument("--load", action="store_true", help="also load into the database in ASP_DATABASE_URL")
    args = ap.parse_args(argv)
    ds = generate(args.seed, args.contacts, args.deals, args.documents)
    write_dataset(ds, args.out)
    print(format_summary(summarize(ds)))
    print(f"written to {args.out}")
    if args.load:
        from .load import load_dataset

        dsn = os.environ.get("ASP_DATABASE_URL", "")
        if not dsn:
            raise SystemExit("error: --load needs ASP_DATABASE_URL")
        print("loaded:", load_dataset(dsn, args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
