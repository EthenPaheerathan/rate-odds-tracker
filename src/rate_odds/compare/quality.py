"""Confidence label for each gap row: "ok" or "low".

A "low" gap is still stored, but it should not be read as a real disagreement between markets.
It usually means the prediction-market prices behind it are thin or stale. Pure functions;
thresholds come from config/sources.yaml (quality section).
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULTS = {
    "max_last_trade_mass": 0.10,     # share of PM probability priced off last trade instead of a tight mid
    "max_ladder_violations": 2,      # KXFED "greater than" prices that go the wrong way
    "max_ladder_last_trade_share": 0.5,
    "max_abs_gap_bp": 25.0,          # bigger than one full 25bp step: almost always a data problem
    "min_total_volume": 0.0,         # optional; 0 disables
}


@dataclass(frozen=True)
class QualityInputs:
    venue: str
    gap_bp: float
    overround: float | None = None
    last_trade_mass: float | None = None
    ladder_violations: int | None = None
    ladder_last_trade_share: float | None = None
    upstream_low: bool = False        # KXFED increments chain off the previous meeting
    total_volume: float | None = None


def assess(q: QualityInputs, overround_ok: tuple[float, float] = (0.95, 1.10), thresholds: dict | None = None) -> tuple[str, list[str]]:
    t = {**DEFAULTS, **(thresholds or {})}
    notes: list[str] = []
    if q.overround is not None and not (overround_ok[0] <= q.overround <= overround_ok[1]):
        notes.append(f"prices add up to {q.overround:.2f}, outside {overround_ok[0]:.2f}-{overround_ok[1]:.2f}")
    if q.last_trade_mass is not None and q.last_trade_mass > t["max_last_trade_mass"]:
        notes.append(f"{q.last_trade_mass:.0%} of probability priced off last trade (wide or one-sided quotes)")
    if q.ladder_violations is not None and q.ladder_violations > t["max_ladder_violations"]:
        notes.append(f"ladder prices out of order at {q.ladder_violations} strikes (thin market)")
    if q.ladder_last_trade_share is not None and q.ladder_last_trade_share > t["max_ladder_last_trade_share"]:
        notes.append(f"{q.ladder_last_trade_share:.0%} of ladder strikes priced off last trade")
    if q.upstream_low:
        notes.append("built on an earlier meeting's low-confidence ladder")
    if abs(q.gap_bp) > t["max_abs_gap_bp"]:
        notes.append(f"gap of {q.gap_bp:+.1f}bp is larger than one 25bp step")
    if t["min_total_volume"] and q.total_volume is not None and q.total_volume < t["min_total_volume"]:
        notes.append(f"volume {q.total_volume:.0f} below {t['min_total_volume']:.0f}")
    return ("low" if notes else "ok"), notes
