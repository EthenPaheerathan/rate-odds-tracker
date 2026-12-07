"""Gap metrics between prediction-market and rates-market views. CLAUDE.md section 3d.

These are measurements of disagreement between two sets of market prices. Nothing here
is a recommendation or signal.
"""

from __future__ import annotations

from dataclasses import dataclass

from rate_odds.derive.pm_distribution import Distribution


@dataclass(frozen=True)
class GapRow:
    gap_bp: float
    gap_pp: float | None
    tail_mass_pm: float | None


def gap_bp(pm_expected_delta_bp: float, rates_expected_delta_bp: float) -> float:
    """PRIMARY: E_PM[delta] - E_rates[delta], in bp."""
    return pm_expected_delta_bp - rates_expected_delta_bp


def adjacent_buckets(rates_two_bucket: dict[float, float]) -> tuple[float, float]:
    """(inner, outer) bucket values from the rates two-bucket split; outer is the 'move' bucket
    (further from zero). For an exact multiple of 25 the single bucket is both."""
    keys = sorted(rates_two_bucket, key=abs)
    if len(keys) == 1:
        k = keys[0]
        if k == 0:  # pure hold priced: compare against a 25bp move... direction undefined
            return 0.0, 0.0
        return k - 25.0 * (1 if k > 0 else -1), k
    return keys[0], keys[1]


def gap_pp(pm: Distribution, rates_two_bucket: dict[float, float], open_bucket_bp: int = 50) -> tuple[float | None, float | None]:
    """SECONDARY: PM probability of the 'move' bucket, conditional on the two futures-adjacent
    buckets, minus the rates-implied move probability. Also returns PM tail mass outside
    those two buckets. Returns (None, None) when the adjacent buckets are undefined."""
    inner, outer = adjacent_buckets(rates_two_bucket)
    if inner == outer:
        return None, None
    p_inner = pm.prob_of_value(inner, open_bucket_bp)
    p_outer = pm.prob_of_value(outer, open_bucket_bp)
    both = p_inner + p_outer
    tail = max(0.0, 1.0 - both)
    if both <= 0:
        return None, tail
    rates_move = rates_two_bucket.get(outer, 0.0)
    return (p_outer / both - rates_move) * 100.0, tail


def cross_venue_bp(kalshi_expected_delta_bp: float | None, polymarket_expected_delta_bp: float | None) -> float | None:
    if kalshi_expected_delta_bp is None or polymarket_expected_delta_bp is None:
        return None
    return kalshi_expected_delta_bp - polymarket_expected_delta_bp
