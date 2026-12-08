"""Command line: `rate-odds daily | backfill --start YYYY-MM-DD | score | leadlag --days N`."""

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
    d = sub.add_parser("daily", help="fetch today's data and write gaps for every upcoming meeting")
    d.add_argument("--asof", type=date.fromisoformat, default=None)
    d.add_argument("--cb", choices=["all", "fed", "boe"], default="all")
    b = sub.add_parser("backfill", help="rebuild daily history")
    b.add_argument("--start", type=date.fromisoformat, required=True)
    b.add_argument("--end", type=date.fromisoformat, default=None)
    sc = sub.add_parser("score", help="read actual decisions and score each source's earlier forecasts")
    sc.add_argument("--cb", choices=["all", "fed", "boe"], default="all")
    ll = sub.add_parser("leadlag", help="hourly reaction of each market to recent CPI/FOMC/MPC events")
    ll.add_argument("--days", type=int, default=30, help="look back this many days (Yahoo keeps ~730)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "daily":
        failed = []
        if args.cb in ("all", "fed"):
            from rate_odds.pipeline import run, summary
            try:
                print(summary(run(args.asof)))
            except Exception:  # noqa: BLE001 - one central bank failing should not stop the other
                logging.exception("Fed run failed")
                failed.append("fed")
        if args.cb in ("all", "boe"):
            from rate_odds.pipeline_boe import run_boe, summary_boe
            try:
                print(summary_boe(run_boe(args.asof)))
            except Exception:  # noqa: BLE001
                logging.exception("BoE run failed")
                failed.append("boe")
        return 1 if failed else 0
    elif args.cmd == "score":
        import sqlite3
        from rate_odds.accuracy import run_score, summary_scores
        from rate_odds.config import repo_path, sources
        run_score(("fed", "boe") if args.cb == "all" else (args.cb,))
        con = sqlite3.connect(repo_path(sources()["paths"]["db_path"]))
        print(summary_scores(con))
        con.close()
    elif args.cmd == "leadlag":
        from rate_odds.leadlag_run import run_leadlag
        print(f"lead/lag: {run_leadlag(args.days)} source/meeting path(s) stored")
    elif args.cmd == "backfill":
        from rate_odds.backfill import run_backfill
        run_backfill(args.start, args.end)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
