"""Actual policy decisions, read from official rate series (no hand entry needed).

Fed: change in the upper bound of the target range (NY Fed `targetRateTo`) from the decision day
to the effective day. BoE: change in Bank Rate (IADB IUDBEDR) across the announcement day.
Polymarket resolves Fed markets on the upper bound too, so the definitions line up.
"""

from __future__ import annotations

from datetime import date

from rate_odds.calendars import Meeting


def _last_on_or_before(series: list[tuple[date, float]], d: date) -> float | None:
    vals = [v for dd, v in series if dd <= d]
    return vals[-1] if vals else None


def _first_on_or_after(series: list[tuple[date, float]], d: date) -> float | None:
    for dd, v in series:
        if dd >= d:
            return v
    return None


def outcomes_from_series(series: list[tuple[date, float]], meetings: list[Meeting], asof: date) -> dict[str, float]:
    """{meeting_id: actual change in bp} for meetings already decided and covered by `series`.

    series: (date, policy rate in percent), sorted. The rate before is the last value strictly
    before the effective date; the rate after is the first value on or after it.
    """
    series = sorted(series)
    out: dict[str, float] = {}
    for m in meetings:
        if not m.has_decision or m.effective_date > asof:
            continue
        before = _last_on_or_before(series, date.fromordinal(m.effective_date.toordinal() - 1))
        after = _first_on_or_after(series, m.effective_date)
        if before is None or after is None:
            continue
        out[m.meeting_id] = round((after - before) * 100.0, 6)
    return out
