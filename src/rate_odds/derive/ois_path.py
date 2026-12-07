"""BoE OIS forward curve -> per-meeting expected Bank Rate. CLAUDE.md section 3c. Pure functions.

Steps:
1. Instantaneous forward f (continuously compounded, Act/365, percent) -> simple overnight rate
   r_on = 365 * (exp(f/365) - 1). The difference from f is under 1bp at normal rate levels.
2. Linear interpolation of f between the curve's monthly maturities to each calendar day
   (flat beyond the first and last maturities).
3. For meeting k, average r_on over the window W_k = [effective_k, effective_{k+1}).
   The last meeting's window runs `last_window_days` past its effective date.
4. E[Bank Rate after k] = S_k - s, where s = trailing-20-business-day mean(SONIA - Bank Rate).
5. E[change at k] = E_k - E_{k-1}, with E_0 = current Bank Rate. Two-bucket split as for the Fed.

Caveats: the BoE curve is a smoothed spline on a monthly grid, so the first meeting is the least
reliable, and the curve is dated T-1.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, timedelta

DAYS_PER_MONTH = 365.0 / 12.0


def overnight_simple(f_pct: float) -> float:
    """Continuously compounded instantaneous forward (percent) -> simple annual overnight rate (percent)."""
    return 100.0 * 365.0 * (math.exp(f_pct / 100.0 / 365.0) - 1.0)


def forward_at(maturities_months: list[float], rates_pct: list[float], t_months: float) -> float:
    if len(maturities_months) != len(rates_pct) or not maturities_months:
        raise ValueError("curve must have matching, non-empty maturities and rates")
    ms, rs = maturities_months, rates_pct
    if t_months <= ms[0]:
        return rs[0]
    if t_months >= ms[-1]:
        return rs[-1]
    i = bisect_right(ms, t_months) - 1
    w = (t_months - ms[i]) / (ms[i + 1] - ms[i])
    return rs[i] + w * (rs[i + 1] - rs[i])


def window_mean_overnight(curve_date: date, maturities_months: list[float], rates_pct: list[float],
                          start: date, end: date) -> float:
    """Mean simple overnight rate over calendar days [start, end)."""
    if end <= start:
        raise ValueError("empty window")
    total, n, d = 0.0, 0, start
    while d < end:
        t = (d - curve_date).days / DAYS_PER_MONTH
        total += overnight_simple(forward_at(maturities_months, rates_pct, t))
        n += 1
        d += timedelta(days=1)
    return total / n


@dataclass(frozen=True)
class OisMeeting:
    decision_date: date
    effective_date: date
    window_start: date
    window_end: date
    mean_overnight: float      # S_k, percent
    expected_rate: float       # E_k = S_k - s, percent
    previous_rate: float       # E_{k-1}, percent

    @property
    def expected_delta_bp(self) -> float:
        return (self.expected_rate - self.previous_rate) * 100.0


@dataclass
class OisPathResult:
    meetings: list[OisMeeting]
    notes: list[str] = field(default_factory=list)


def ois_path(curve_date: date, maturities_months: list[float], rates_pct: list[float],
             effective_dates: dict[date, date], spread: float, current_bank_rate: float,
             last_window_days: int = 42) -> OisPathResult:
    """effective_dates: {decision_date: effective_date} for upcoming meetings WITH a decision."""
    items = sorted((eff, dec) for dec, eff in effective_dates.items() if eff > curve_date)
    horizon = curve_date + timedelta(days=round(maturities_months[-1] * DAYS_PER_MONTH))
    notes: list[str] = []
    out: list[OisMeeting] = []
    prev = current_bank_rate
    for i, (eff, dec) in enumerate(items):
        end = items[i + 1][0] if i + 1 < len(items) else eff + timedelta(days=last_window_days)
        if eff >= horizon:
            notes.append(f"{dec}: beyond the curve's last maturity; skipped")
            break
        if end > horizon:
            notes.append(f"{dec}: window runs past the curve's last maturity (flat extrapolation)")
        s_k = window_mean_overnight(curve_date, maturities_months, rates_pct, eff, end)
        e_k = s_k - spread
        out.append(OisMeeting(dec, eff, eff, end, s_k, e_k, prev))
        prev = e_k
    if out:
        notes.append("first-meeting estimate is the least reliable (smoothed monthly-grid curve)")
    return OisPathResult(out, notes)


def sonia_bank_rate_spread(sonia: list[float], bank_rate: list[float]) -> float:
    if not sonia or len(sonia) != len(bank_rate):
        raise ValueError("need equal-length, non-empty series")
    return sum(a - b for a, b in zip(sonia, bank_rate)) / len(sonia)
