"""Compare our futures-implied Fed odds with numbers hand-copied from the CME FedWatch website.

CME's page is checked by hand only (CLAUDE.md 1: do not scrape). You copy its "probabilities by
target rate" for a meeting into tests/manual_fedwatch.csv; `scripts/check_fedwatch.py` lines them
up against what our daily run stored for the same date.

FedWatch shows, for each meeting, the probability of each target range AFTER that meeting
(cumulative from today), so we compare against our cumulative distribution, not the per-meeting one.

Tolerances (CLAUDE.md 7): next meeting within 3 percentage points on every range; the meeting
after within 6pp; later meetings are shown for information (10pp). Expected upper bound within 3bp.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

TOL_PP = {0: 3.0, 1: 6.0}
TOL_PP_LATER = 10.0
TOL_EXPECTED_BP = 3.0


def parse_range_upper(text: str) -> float:
    """'375-400' or '3.75-4.00' or '3.75%-4.00%' -> upper bound in percent (4.00)."""
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]
    if len(nums) != 2:
        raise ValueError(f"cannot read target range {text!r}; type it like 375-400")
    upper = nums[1]
    return upper / 100.0 if upper > 20 else upper   # 400 (bp) or 4.00 (%)


@dataclass
class CmeRow:
    date: str
    meeting: str
    upper_pct: float
    prob: float          # 0-1


def load_manual(path: Path) -> list[CmeRow]:
    rows = []
    with path.open(encoding="utf-8") as fh:
        for r in csv.DictReader(line for line in fh if not line.startswith("#")):
            if not (r.get("date") or "").strip():
                continue
            rows.append(CmeRow(r["date"].strip(), r["meeting"].strip(),
                               round(parse_range_upper(r["target_range"]), 4), float(r["cme_pct"]) / 100.0))
    return rows


@dataclass
class MeetingCheck:
    date: str
    meeting: str
    meeting_index: int                 # 0 = next meeting from that date
    rows: list[tuple[float, float, float]]   # (upper %, CME prob, our prob)
    max_diff_pp: float
    cme_expected_upper: float
    our_expected_upper: float
    tolerance_pp: float

    @property
    def expected_diff_bp(self) -> float:
        return (self.our_expected_upper - self.cme_expected_upper) * 100

    @property
    def passed(self) -> bool:
        return self.max_diff_pp <= self.tolerance_pp and abs(self.expected_diff_bp) <= TOL_EXPECTED_BP


def compare(cme: dict[float, float], ours: dict[float, float]) -> tuple[list[tuple[float, float, float]], float]:
    keys = sorted(set(cme) | {k for k, v in ours.items() if v >= 0.005})
    rows = [(k, cme.get(k, 0.0), ours.get(k, 0.0)) for k in keys]
    return rows, max(abs(c - o) for _, c, o in rows) * 100


def our_cumulative(con: sqlite3.Connection, date: str) -> tuple[dict[str, dict[float, float]], list[str]]:
    """{meeting_date: {upper %: prob}} from our stored run for `date`, plus meetings in order."""
    res = con.execute("SELECT meeting_id, rate_before, p_buckets_json FROM rates_implied "
                      "WHERE asof_date = ? AND cb = 'fed' AND method = 'fedwatch_zq' ORDER BY meeting_id",
                      (date,)).fetchall()
    if not res:
        return {}, []
    current_upper = res[0][1]
    out = {}
    order = []
    for mid, _, pj in res:
        cum = json.loads(pj)["cumulative"]
        d = mid.replace("FED-", "")
        out[d] = {round(current_upper + float(k) / 100.0, 4): v for k, v in cum.items()}
        order.append(d)
    return out, order


def run_checks(con: sqlite3.Connection, manual: list[CmeRow]) -> tuple[list[MeetingCheck], list[str]]:
    problems: list[str] = []
    groups: dict[tuple[str, str], dict[float, float]] = {}
    for r in manual:
        groups.setdefault((r.date, r.meeting), {})[r.upper_pct] = r.prob
    checks = []
    for (date, meeting), cme in sorted(groups.items()):
        total = sum(cme.values())
        if not 0.97 <= total <= 1.03:
            problems.append(f"{date} {meeting}: your CME numbers add up to {total:.0%}; check for a typo")
        ours_all, order = our_cumulative(con, date)
        if not ours_all:
            problems.append(f"{date}: no Fed run stored for this date. Run `python -m rate_odds daily` that day.")
            continue
        if meeting not in ours_all:
            problems.append(f"{date} {meeting}: not a meeting in our run (we have {', '.join(order)})")
            continue
        rows, max_pp = compare(cme, ours_all[meeting])
        idx = order.index(meeting)
        checks.append(MeetingCheck(
            date, meeting, idx, rows, max_pp,
            cme_expected_upper=sum(k * v for k, v in cme.items()) / (total or 1),
            our_expected_upper=sum(k * v for k, v in ours_all[meeting].items()),
            tolerance_pp=TOL_PP.get(idx, TOL_PP_LATER)))
    return checks, problems


def report(checks: list[MeetingCheck], problems: list[str]) -> str:
    lines = []
    for c in checks:
        status = "PASS" if c.passed else "FAIL"
        which = ["next meeting", "meeting after"][c.meeting_index] if c.meeting_index < 2 else "later meeting (info only)"
        lines.append(f"\n{status}  {c.date}  meeting {c.meeting}  ({which}; limit {c.tolerance_pp:g}pp)")
        lines.append(f"      {'range (upper)':<15}{'CME':>8}{'ours':>8}{'diff':>8}")
        for k, cp, op in c.rows:
            lines.append(f"      {f'{k - 0.25:.2f}-{k:.2f}':<15}{cp:>8.1%}{op:>8.1%}{(op - cp) * 100:>+7.1f}pp")
        lines.append(f"      biggest difference {c.max_diff_pp:.1f}pp; expected upper bound CME {c.cme_expected_upper:.3f}% "
                     f"vs ours {c.our_expected_upper:.3f}% ({c.expected_diff_bp:+.1f}bp, limit {TOL_EXPECTED_BP:g}bp)")
    if problems:
        lines.append("\nProblems:")
        lines.extend(f"  - {p}" for p in problems)
    n_pass = sum(c.passed for c in checks if c.meeting_index < 2)
    n_req = sum(1 for c in checks if c.meeting_index < 2)
    lines.append(f"\nSummary: {n_pass}/{n_req} required checks passed (next meeting and the one after).")
    return "\n".join(lines)
