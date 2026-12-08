"""How much of a futures-vs-prediction-market gap could be a risk premium.

Fed funds futures (and OIS) prices are not pure forecasts: on average the futures-implied rate
has sat ABOVE the rate that was later realised, because holders want compensation for rate risk.
Piazzesi & Swanson (2008, J. Monetary Economics; NBER w10547) estimate the average excess return
on fed funds futures, 1988-2005, at about 2.9 / 6.3 / 10.5 / 16.1 / 23.2 / 30.7 bp for contracts
1-6 months ahead (Table 1, unannualised). Prediction-market prices carry no such hedging premium
in principle, so part of a negative gap (PM expects a lower rate than futures) can be premium.

The premium varies over time (it is smaller in calm, low-rate periods and was near zero at the
zero lower bound), so it enters as a scale the user can move, not as a fact. All functions pure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

DAYS_PER_MONTH = 365.25 / 12

# Piazzesi & Swanson (2008), Table 1 Panel A, unannualised average excess returns (bp).
PIAZZESI_SWANSON_BP = {1: 2.9, 2: 6.3, 3: 10.5, 4: 16.1, 5: 23.2, 6: 30.7}


def cumulative_premium_bp(horizon_months: float, table: dict[float, float] | None = None,
                          scale: float = 1.0, max_months: float = 12.0) -> tuple[float, bool]:
    """Premium on the expected rate level `horizon_months` ahead, and whether it was extrapolated.

    Linear between table points with (0, 0) added; beyond the last point the last slope is
    continued up to `max_months`, then held flat.
    """
    table = dict(table or PIAZZESI_SWANSON_BP)
    pts = sorted({0.0: 0.0, **{float(k): float(v) for k, v in table.items()}}.items())
    h = max(0.0, horizon_months)
    extrapolated = h > pts[-1][0]
    if not extrapolated:
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= h <= x1:
                return scale * (y0 + (y1 - y0) * (h - x0) / (x1 - x0)), False
    (x0, y0), (x1, y1) = pts[-2], pts[-1]
    slope = (y1 - y0) / (x1 - x0)
    return scale * (y1 + slope * (min(h, max_months) - x1)), True


@dataclass(frozen=True)
class PremiumAdjusted:
    meeting_id: str
    horizon_months: float
    rates_delta_bp: float
    premium_bp: float        # premium attributed to this meeting's change (increment)
    adjusted_delta_bp: float  # rates change with the premium taken out
    extrapolated: bool


def adjust_path(asof: date, meetings: list[tuple[str, date, float]], table: dict[float, float] | None = None,
                scale: float = 1.0) -> list[PremiumAdjusted]:
    """meetings: (meeting_id, effective_date, rates-implied expected change in bp), in date order.

    The premium on the rate level after meeting k is pi(h_k), h_k = months from `asof` to the
    effective date. The part attributed to meeting k's change is pi(h_k) - pi(h_{k-1}).
    """
    out: list[PremiumAdjusted] = []
    prev = 0.0
    for mid, eff, delta in meetings:
        h = max(0.0, (eff - asof).days / DAYS_PER_MONTH)
        cum, extra = cumulative_premium_bp(h, table, scale)
        inc = cum - prev
        prev = cum
        out.append(PremiumAdjusted(mid, h, delta, inc, delta - inc, extra))
    return out


def share_explained(gap_bp: float, premium_bp: float) -> float | None:
    """Share of a gap (PM minus rates) that the premium could account for, 0..1.

    Taking the premium out of the rates side moves the gap from g to g + premium. The share is
    how much closer to zero that gets, capped at 1. None when the gap is ~0.
    """
    if abs(gap_bp) < 1e-9:
        return None
    return max(0.0, min(1.0, 1.0 - abs(gap_bp + premium_bp) / abs(gap_bp)))
