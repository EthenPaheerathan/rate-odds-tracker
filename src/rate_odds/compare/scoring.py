"""Ex-post accuracy of each source once a decision is known. CLAUDE.md section 3d."""

from __future__ import annotations

import math


def brier_score(probs: dict[float, float], actual_bp: float) -> float:
    """Multi-category Brier score: sum_i (p_i - 1[i == actual])^2. Lower is better."""
    keys = set(probs) | {actual_bp}
    return sum((probs.get(k, 0.0) - (1.0 if k == actual_bp else 0.0)) ** 2 for k in keys)


def log_score(probs: dict[float, float], actual_bp: float, floor: float = 1e-6) -> float:
    """log(p_actual), floored to avoid -inf. Higher is better."""
    return math.log(max(probs.get(actual_bp, 0.0), floor))


HORIZONS_DAYS = (1, 7, 30, 60)
