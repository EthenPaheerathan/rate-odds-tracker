"""Fed funds futures (ZQ) -> per-meeting expected rate change. CLAUDE.md section 3b.

Replicates the published CME FedWatch method with free inputs. All functions are pure.
Rates are in percent; changes are returned in basis points.
"""

from __future__ import annotations

import calendar
import math
from dataclasses import dataclass, field
from datetime import date

MONTH_CODES = "FGHJKMNQUVXZ"  # Jan..Dec


def zq_ticker(year: int, month: int, template: str = "ZQ{code}{yy}.CBT") -> str:
    return template.format(code=MONTH_CODES[month - 1], yy=f"{year % 100:02d}")


def zq_months(asof: date, months_forward: int = 18) -> list[tuple[int, int]]:
    """(year, month) for the current contract month and the next `months_forward - 1` months."""
    out = []
    y, m = asof.year, asof.month
    for _ in range(months_forward):
        out.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def implied_avg_rate(price: float) -> float:
    """ZQ settles on 100 - average daily EFFR over the calendar month."""
    return 100.0 - price


def _next_month(ym: tuple[int, int]) -> tuple[int, int]:
    y, m = ym
    return (y + 1, 1) if m == 12 else (y, m + 1)


@dataclass(frozen=True)
class MeetingImplied:
    decision_date: date
    effective_date: date
    rate_start: float      # EFFR-basis, percent
    rate_end: float        # EFFR-basis, percent
    rule_used: str         # "same_month" | "next_month_avg"
    days_before: int       # N
    days_after: int        # M

    @property
    def expected_delta_bp(self) -> float:
        return (self.rate_end - self.rate_start) * 100.0


@dataclass
class FedWatchResult:
    meetings: list[MeetingImplied]
    notes: list[str] = field(default_factory=list)


def fedwatch_path(
    asof: date,
    current_effr: float,
    month_avg: dict[tuple[int, int], float],
    effective_dates: dict[date, date],
    late_month_min_days: int = 8,
) -> FedWatchResult:
    """Walk forward month by month from `asof`'s month.

    month_avg: {(year, month): 100 - ZQ price}. Months must be contiguous from asof's month;
        the walk stops at the first missing month.
    effective_dates: {decision_date: effective_date} for meetings WITH a decision only
        (no_decision meetings, e.g. Oct 2027, must be excluded by the caller).
    """
    by_month: dict[tuple[int, int], list[date]] = {}
    for dec, eff in effective_dates.items():
        if eff <= asof:
            continue
        by_month.setdefault((eff.year, eff.month), []).append(dec)

    notes: list[str] = []
    out: list[MeetingImplied] = []
    r_start = current_effr
    ym = (asof.year, asof.month)
    while ym in month_avg:
        rbar = month_avg[ym]
        decs = sorted(by_month.get(ym, []))
        if len(decs) > 1:
            notes.append(f"{ym}: {len(decs)} meetings in one month; only the first is resolved")
        if not decs:
            r_start = rbar
            ym = _next_month(ym)
            continue
        dec = decs[0]
        eff = effective_dates[dec]
        days_in_month = calendar.monthrange(*ym)[1]
        n = eff.day - 1
        m = days_in_month - n
        nxt = _next_month(ym)
        if m < late_month_min_days and nxt not in by_month and nxt in month_avg:
            r_end = month_avg[nxt]
            rule = "next_month_avg"
            notes.append(f"{dec}: M={m}<{late_month_min_days}, used next month's average")
        else:
            r_end = (days_in_month * rbar - n * r_start) / m
            rule = "same_month"
        out.append(MeetingImplied(dec, eff, r_start, r_end, rule, n, m))
        r_start = r_end
        ym = nxt
    missing = [d for d in effective_dates if effective_dates[d] > asof and d not in {x.decision_date for x in out}]
    if missing:
        notes.append(f"no futures coverage for meetings: {sorted(missing)}")
    return FedWatchResult(out, notes)


def two_bucket(delta_bp: float, step: float = 25.0) -> dict[float, float]:
    """n = floor(|D|/step), p = |D|/step - n. P(n*step move) = 1-p, P((n+1)*step move) = p, sign of D."""
    sign = -1.0 if delta_bp < 0 else 1.0
    x = abs(delta_bp) / step
    n = math.floor(x + 1e-12)
    p = x - n
    if p < 1e-9:
        return {sign * n * step + 0.0: 1.0}
    return {sign * n * step + 0.0: 1.0 - p, sign * (n + 1) * step + 0.0: p}


def convolve(a: dict[float, float], b: dict[float, float]) -> dict[float, float]:
    out: dict[float, float] = {}
    for ka, pa in a.items():
        for kb, pb in b.items():
            k = round(ka + kb, 6)
            out[k] = out.get(k, 0.0) + pa * pb
    return dict(sorted(out.items()))


def cumulative_distributions(per_meeting: list[dict[float, float]]) -> list[dict[float, float]]:
    """Binary-tree chaining: distribution of the cumulative change after each meeting,
    treating per-meeting moves as independent (as FedWatch does)."""
    out: list[dict[float, float]] = []
    acc = {0.0: 1.0}
    for d in per_meeting:
        acc = convolve(acc, d)
        out.append(acc)
    return out


def effr_lower_bound_spread(effr: list[float], lower_bound: list[float]) -> float:
    """Mean EFFR - target lower bound over the supplied window (caller passes trailing 20 bd)."""
    if not effr or len(effr) != len(lower_bound):
        raise ValueError("need equal-length, non-empty series")
    return sum(e - lb for e, lb in zip(effr, lower_bound)) / len(effr)


def target_upper_path(current_upper: float, deltas_bp: list[float]) -> list[tuple[float, float]]:
    """(expected upper bound before, after) each meeting: add expected changes to the current range."""
    path = []
    before = current_upper
    for d in deltas_bp:
        after = before + d / 100.0
        path.append((before, after))
        before = after
    return path
