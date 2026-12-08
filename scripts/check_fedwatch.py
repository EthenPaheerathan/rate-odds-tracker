"""Check our Fed futures odds against numbers you copied from the CME FedWatch website.

1. After running `python -m rate_odds daily`, open https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html
2. For the next two meetings, type each target range and its probability into tests/manual_fedwatch.csv
3. Run:  python scripts\\check_fedwatch.py
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rate_odds.compare.fedwatch_check import load_manual, report, run_checks  # noqa: E402
from rate_odds.config import REPO_ROOT, repo_path, sources  # noqa: E402


def main() -> int:
    csv_path = REPO_ROOT / "tests" / "manual_fedwatch.csv"
    manual = load_manual(csv_path)
    if not manual:
        print(f"No rows in {csv_path} yet. Copy today's FedWatch numbers in (see the example lines at the top).")
        return 1
    db = repo_path(sources()["paths"]["db_path"])
    if not db.exists():
        print("No database yet: run `python -m rate_odds daily` first.")
        return 1
    checks, problems = run_checks(sqlite3.connect(db), manual)
    print(report(checks, problems))
    return 0 if checks and all(c.passed for c in checks if c.meeting_index < 2) and not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
