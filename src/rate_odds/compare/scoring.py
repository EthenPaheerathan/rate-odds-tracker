"""Ex-post accuracy of each source once a decision is known. CLAUDE.md section 3d.

Each source gives a probability for each outcome bucket (keys are bucket values in bp:
0 = hold, -25 = cut 25, -50 = open-ended "cut 50+" ...). After the meeting the actual change
is known and each forecast is scored. All functions are pure.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

HORIZONS_DAYS = (1, 7, 30, 60)


def resolve_key(probs: dict[float, float], actual_bp: float, tol: float = 1e-6) -> float | None:
    """Which bucket key the actual change falls in.

    Exact match first. Otherwise the open-ended tail bucket on the same side (the key with the
    largest magnitude and the same sign, if the actual change is at least that large).
    Returns None if no key covers it (e.g. the rates side only had hold and cut 25, and the
    actual move was a hike): the forecast then put zero probability on the outcome.
    """
    for k in probs:
        if abs(float(k) - actual_bp) < tol:
            return k
    same_side = [k for k in probs if float(k) != 0 and (float(k) > 0) == (actual_bp > 0)]
    if actual_bp != 0 and same_side:
        tail = max(same_side, key=lambda k: abs(float(k)))
        if abs(actual_bp) >= abs(float(tail)):
            return tail
    return None


def prob_of_actual(probs: dict[float, float], actual_bp: float) -> float:
    k = resolve_key(probs, actual_bp)
    return 0.0 if k is None else float(probs[k])


def brier_score(probs: dict[float, float], actual_bp: float) -> float:
    """Multi-category Brier score: sum_i (p_i - 1[i == actual])^2. 0 is perfect, 2 is worst."""
    k = resolve_key(probs, actual_bp)
    s = sum((float(p) - (1.0 if key == k else 0.0)) ** 2 for key, p in probs.items())
    return s + (1.0 if k is None else 0.0)


def log_score(probs: dict[float, float], actual_bp: float, floor: float = 1e-4) -> float:
    """log(p_actual), floored at log(1e-4) so one zero does not dominate an average. Higher is better."""
    return math.log(max(prob_of_actual(probs, actual_bp), floor))


def expected_value(probs: dict[float, float]) -> float:
    tot = sum(probs.values())
    return sum(float(k) * p for k, p in probs.items()) / tot if tot else float("nan")


@dataclass(frozen=True)
class Score:
    prob_actual: float
    brier: float
    log_score: float
    expected_delta_bp: float
    error_bp: float          # expected - actual (positive = expected a higher rate than happened)


def score(probs: dict[float, float], actual_bp: float, expected_delta_bp: float | None = None) -> Score:
    e = expected_value(probs) if expected_delta_bp is None else expected_delta_bp
    return Score(prob_of_actual(probs, actual_bp), brier_score(probs, actual_bp),
                 log_score(probs, actual_bp), e, e - actual_bp)


def pick_snapshot(available: list[str], decision_date: str, horizon_days: int, tolerance_days: int = 3) -> str | None:
    """Latest as-of date at least `horizon_days` before the decision, within `tolerance_days`."""
    from datetime import date, timedelta
    target = date.fromisoformat(decision_date) - timedelta(days=horizon_days)
    ok = [a for a in available if target - timedelta(days=tolerance_days) <= date.fromisoformat(a) <= target]
    return max(ok) if ok else None
