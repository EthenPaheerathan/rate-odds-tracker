"""Which market reacts first to news (CPI releases, FOMC decisions, speeches).

Input: hourly series of each source's expected change for one meeting around one event.
Output: the move across the event and how many hours each source took to complete half of it.
Hourly bars are the finest history all three sources give for free (Kalshi candlesticks,
Polymarket prices-history, Yahoo 60-minute futures bars), so leads shorter than an hour are
not visible. All functions are pure.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Response:
    pre_bp: float | None
    post_bp: float | None
    move_bp: float | None
    t_half_h: float | None   # hours after the event until half the move was done
    n_points: int
    material: bool           # |move| >= min_move_bp


def _value_at_or_before(points: list[tuple[float, float]], t: float) -> float | None:
    v = None
    for ts, x in points:
        if ts <= t:
            v = x
        else:
            break
    return v


def event_response(points: list[tuple[float, float]], t0: float,
                   post_hours: float = 24.0, min_move_bp: float = 2.0) -> Response:
    """points: (unix seconds, expected change bp), any order, each stamped at the END of its bar.
    t0: event time (unix seconds).

    pre = last value at or before t0; post = last value at or before t0 + post_hours.
    t_half = hours from t0 to the first point after t0 that has covered half of (post - pre).
    """
    pts = sorted((float(t), float(v)) for t, v in points if v is not None and not math.isnan(v))
    pre = _value_at_or_before(pts, t0)
    post = _value_at_or_before(pts, t0 + post_hours * 3600)
    if pre is None or post is None:
        return Response(pre, post, None, None, len(pts), False)
    move = post - pre
    material = abs(move) >= min_move_bp
    t_half = None
    if material:
        for t, v in pts:
            if t <= t0:
                continue
            if t > t0 + post_hours * 3600:
                break
            if (v - pre) / move >= 0.5:
                t_half = (t - t0) / 3600
                break
    return Response(pre, post, move, t_half, len(pts), material)


def hourly_changes(points: list[tuple[float, float]], start: float, end: float) -> list[float]:
    """Forward-filled hourly values on [start, end], differenced."""
    pts = sorted(points)
    vals = []
    t = start
    while t <= end:
        vals.append(_value_at_or_before(pts, t))
        t += 3600
    return [b - a if a is not None and b is not None else 0.0 for a, b in zip(vals, vals[1:])]


def best_lag(a: list[float], b: list[float], max_lag: int = 3) -> tuple[int, float] | None:
    """Lag (in bars) maximising corr(a[t], b[t+lag]). Positive lag: `a` moves first.
    Returns None if either series never moves."""
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    best = None
    for lag in range(-max_lag, max_lag + 1):
        xs = [a[i] for i in range(n) if 0 <= i + lag < n]
        ys = [b[i + lag] for i in range(n) if 0 <= i + lag < n]
        c = _corr(xs, ys)
        if c is not None and (best is None or c > best[1] + 1e-12):
            best = (lag, c)
    return best


def _corr(x: list[float], y: list[float]) -> float | None:
    if len(x) < 3:
        return None
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sx = math.sqrt(sum((v - mx) ** 2 for v in x))
    sy = math.sqrt(sum((v - my) ** 2 for v in y))
    if sx < 1e-12 or sy < 1e-12:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def lead_hours(t_half_rates: float | None, t_half_pm: float | None) -> float | None:
    """Positive: the rates market got halfway first, by this many hours. Negative: the PM did."""
    if t_half_rates is None or t_half_pm is None:
        return None
    return t_half_pm - t_half_rates
