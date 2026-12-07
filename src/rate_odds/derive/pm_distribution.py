"""Prediction-market quotes -> normalised probability distribution over rate-change buckets.

CLAUDE.md section 3a. All functions are pure.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from rate_odds.derive.buckets import Bucket

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Quote:
    label: str
    bucket: Bucket
    yes_bid: float | None
    yes_ask: float | None
    last: float | None
    volume: float | None = None
    open_interest: float | None = None


@dataclass(frozen=True)
class PricePick:
    price: float | None
    source: str  # "mid" | "last" | "missing"
    flagged: bool


def pick_price(bid: float | None, ask: float | None, last: float | None, max_spread: float = 0.10) -> PricePick:
    """Mid if both sides exist and the spread is <= max_spread; otherwise last trade (flagged)."""
    if bid is not None and ask is not None and ask >= bid and (ask - bid) <= max_spread + 1e-12:
        return PricePick((bid + ask) / 2, "mid", False)
    if last is not None:
        return PricePick(float(last), "last", True)
    return PricePick(None, "missing", True)


@dataclass
class Distribution:
    buckets: list[Bucket]
    labels: list[str]
    prob_raw: list[float]
    prob_norm: list[float]
    overround: float
    expected_delta_bp: float
    flags: list[str] = field(default_factory=list)
    price_sources: list[str] = field(default_factory=list)  # "mid" | "last" | "missing" per bucket

    @property
    def last_trade_mass(self) -> float:
        """Normalised probability that rests on last-trade or missing prices rather than a tight mid."""
        return sum(p for p, s in zip(self.prob_norm, self.price_sources) if s != "mid")

    def prob_of_value(self, bp: float, open_bucket_bp: int = 50) -> float:
        """Probability mass on the bucket whose representative value equals bp
        (or which contains bp, for open buckets)."""
        for b, p in zip(self.buckets, self.prob_norm):
            if b.is_open:
                if b.contains(bp):
                    return p
            elif abs(b.value(open_bucket_bp) - bp) < 1e-9:
                return p
        return 0.0


def build_distribution(
    quotes: list[Quote],
    open_bucket_bp: int = 50,
    max_spread: float = 0.10,
    overround_ok: tuple[float, float] = (0.95, 1.10),
) -> Distribution:
    if not quotes:
        raise ValueError("no quotes")
    flags: list[str] = []
    raw: list[float] = []
    sources: list[str] = []
    for q in quotes:
        pick = pick_price(q.yes_bid, q.yes_ask, q.last, max_spread)
        sources.append(pick.source)
        if pick.source == "last":
            flags.append(f"{q.label}: used last trade (spread>{max_spread} or one side missing)")
        if pick.price is None:
            flags.append(f"{q.label}: no price, treated as 0")
        raw.append(max(0.0, pick.price or 0.0))
    overround = sum(raw)
    if overround <= 0:
        raise ValueError("all prices zero or missing")
    if not (overround_ok[0] <= overround <= overround_ok[1]):
        flags.append(f"overround {overround:.3f} outside {overround_ok}")
    norm = [p / overround for p in raw]
    expected = sum(p * q.bucket.value(open_bucket_bp) for p, q in zip(norm, quotes))
    return Distribution(
        buckets=[q.bucket for q in quotes],
        labels=[q.label for q in quotes],
        prob_raw=raw,
        prob_norm=norm,
        overround=overround,
        expected_delta_bp=expected,
        flags=flags,
        price_sources=sources,
    )


# --- Kalshi KXFED ladder: S(T) = P(upper bound > T) ---------------------------------

def isotonic_decreasing(values: list[float]) -> tuple[list[float], int]:
    """Pool-adjacent-violators fit of a non-increasing sequence. Returns (fit, n_violations)."""
    violations = sum(1 for a, b in zip(values, values[1:]) if b > a + 1e-12)
    blocks: list[list[float]] = []  # [sum, count]
    for v in values:
        blocks.append([v, 1])
        while len(blocks) > 1 and blocks[-1][0] / blocks[-1][1] > blocks[-2][0] / blocks[-2][1] + 1e-12:
            s, c = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
    out: list[float] = []
    for s, c in blocks:
        out.extend([s / c] * c)
    return out, violations


@dataclass
class LadderDistribution:
    upper_bounds: list[float]   # percent, candidate upper-bound outcomes
    probs: list[float]
    expected_upper: float
    violations: int


def ladder_to_distribution(strikes: list[float], survival: list[float], step: float = 0.25) -> LadderDistribution:
    """Strikes T (percent, any order) with S(T)=P(upper>T) -> pmf over upper-bound values.

    P(upper = T) = S(T - step) - S(T) for interior points; the lowest outcome takes 1 - S(T_min),
    the top outcome (T_max + step) takes S(T_max). S is clipped to [0,1] and made monotone.
    """
    if len(strikes) != len(survival) or not strikes:
        raise ValueError("strikes/survival length mismatch or empty")
    pairs = sorted(zip(strikes, survival))
    ts = [t for t, _ in pairs]
    s_raw = [min(1.0, max(0.0, s)) for _, s in pairs]
    s_fit, violations = isotonic_decreasing(s_raw)
    if violations:
        log.warning("KXFED ladder: %d monotonicity violation(s) fixed by isotonic regression", violations)
    outcomes = [ts[0]]
    probs = [1.0 - s_fit[0]]
    for i in range(1, len(ts)):
        outcomes.append(ts[i])
        probs.append(s_fit[i - 1] - s_fit[i])
    outcomes.append(round(ts[-1] + step, 4))
    probs.append(s_fit[-1])
    probs = [max(0.0, p) for p in probs]
    total = sum(probs)
    probs = [p / total for p in probs] if total > 0 else probs
    expected = sum(u * p for u, p in zip(outcomes, probs))
    return LadderDistribution(outcomes, probs, expected, violations)
