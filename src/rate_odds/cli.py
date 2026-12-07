"""Command line: `rate-odds daily`, `rate-odds backfill --start YYYY-MM-DD`."""

from __future__ import annotations

import argparse
import logging
from datetime import date

from dotenv import load_dotenv

from rate_odds.config import REPO_ROOT


def main(argv: list[str] | None = None) -> int:
    load_dotenv(REPO_ROOT / ".env")
    ap = argparse.ArgumentParser(prog="rate-odds", description="Prediction-market vs rates-market gap tracker (measurement only)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("daily", help="fetch today's data and write gaps for every upcoming FOMC meeting")
    d.add_argument("--asof", type=date.fromisoformat, default=None)
    b = sub.add_parser("backfill", help="rebuild daily history")
    b.add_argument("--start", type=date.fromisoformat, required=True)
    b.add_argument("--end", type=date.fromisoformat, default=None)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "daily":
        from rate_odds.pipeline import run, summary
        print(summary(run(args.asof)))
    elif args.cmd == "backfill":
        from rate_odds.backfill import run_backfill
        run_backfill(args.start, args.end)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
