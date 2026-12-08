"""Frictions: how big a gap could exist just because prediction-market prices are costly to move.

A quoted probability is only pinned down to within the half bid-ask spread plus the trading fee:
nobody can profitably push a price that is inside that band. Summed over buckets, that gives a
band (in bp) around the prediction market's expected change. A gap inside the band is consistent
with frictions alone. Measurement only: this says how informative a gap is, not what to do about it.

Fees (both charged on the taker side, as rate x price x (1 - price) per $1 contract):
- Kalshi general schedule: 0.07 x C x P x (1 - P), rounded up to the cent per order.
- Polymarket: taker fee rate by category (Economics 0.05, Finance 0.04 at retrieval); makers pay none.
Rates are in config/sources.yaml (frictions block) with their source and retrieval date.
"""

from __future__ import annotations

from dataclasses import dataclass


def fee_per_contract(price: float, fee_rate: float) -> float:
    p = min(max(price, 0.0), 1.0)
    return fee_rate * p * (1.0 - p)


def bucket_cost(bid: float | None, ask: float | None, last: float | None, fee_rate: float,
                missing_side_cost: float = 0.05) -> float:
    """Price uncertainty for one bucket, in probability points.

    Half spread + fee at the mid. If one side of the book is empty, the half spread is not
    observable, so `missing_side_cost` (default 5c) stands in and the band is wider.
    """
    if bid is not None and ask is not None and ask >= bid:
        mid = (bid + ask) / 2
        return (ask - bid) / 2 + fee_per_contract(mid, fee_rate)
    p = last if last is not None else (bid if bid is not None else ask)
    return missing_side_cost + (fee_per_contract(p, fee_rate) if p is not None else 0.0)


@dataclass(frozen=True)
class FrictionBand:
    band_bp: float           # +/- range of E[change] consistent with frictions
    mean_cost_pp: float      # average per-bucket cost, percentage points
    n_buckets: int


def friction_band(buckets: list[tuple[float, float, float | None, float | None, float | None]],
                  fee_rate: float, expected_bp: float | None = None) -> FrictionBand:
    """buckets: (value_bp, prob_norm, bid, ask, last).

    Each bucket's probability could sit anywhere within +/- its cost c_i. Shifting probability
    between buckets moves E[change] by roughly sum_i c_i * |value_i - E|, which is the band.
    """
    if not buckets:
        return FrictionBand(0.0, 0.0, 0)
    e = expected_bp if expected_bp is not None else sum(v * p for v, p, *_ in buckets)
    costs = [bucket_cost(b, a, l, fee_rate) for _, _, b, a, l in buckets]
    band = sum(c * abs(v - e) for c, (v, *_) in zip(costs, buckets))
    return FrictionBand(band, 100 * sum(costs) / len(costs), len(buckets))


def within_frictions(gap_bp: float | None, band_bp: float | None) -> bool | None:
    if gap_bp is None or band_bp is None:
        return None
    return abs(gap_bp) <= band_bp
