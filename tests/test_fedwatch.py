"""Hand-calculated FedWatch cases (CLAUDE.md 3b; tolerance 0.01bp)."""
from datetime import date, timedelta

import pytest

from rate_odds.calendars import load_meetings, upcoming_decisions
from rate_odds.derive.fedwatch import (
    convolve, cumulative_distributions, effr_lower_bound_spread, fedwatch_path, implied_avg_rate,
    target_upper_path, two_bucket, zq_months, zq_ticker,
)

TOL_BP = 0.01


def eff(*ds):
    return {date.fromisoformat(d): date.fromisoformat(d) + timedelta(days=1) for d in ds}


def test_ticker_and_months():
    assert zq_ticker(2026, 12) == "ZQZ26.CBT"
    assert zq_ticker(2027, 1) == "ZQF27.CBT"
    ms = zq_months(date(2026, 12, 7), 18)
    assert ms[0] == (2026, 12) and ms[1] == (2027, 1) and len(ms) == 18 and ms[-1] == (2028, 5)
    assert implied_avg_rate(95.9275) == pytest.approx(4.0725)


def test_mid_month_then_late_month_then_carry():
    # Dec 2026: meeting 9th, effective 10th: N=9, M=22, D=31
    #   r_end = (31*4.0725 - 9*3.89)/22 = 91.2375/22 = 4.1471591  -> +25.7159bp
    # Jan 2027: effective 28th: N=27, M=4 < 8, Feb has no meeting -> r_end = rbar_Feb = 4.315
    #   delta = 4.315 - 4.1471591 = +16.7841bp, rule next_month_avg
    # Feb: no meeting, carry rbar_Feb = 4.315
    # Mar 2027: effective 18th: N=17, M=14, D=31; r_end = (31*4.40 - 17*4.315)/14 = 63.045/14 = 4.5032143
    #   delta = +18.8214bp
    avg = {(2026, 12): 4.0725, (2027, 1): 4.17, (2027, 2): 4.315, (2027, 3): 4.40}
    res = fedwatch_path(date(2026, 12, 7), 3.89, avg, eff("2026-12-09", "2027-01-27", "2027-03-17"))
    dec, jan, mar = res.meetings
    assert dec.rule_used == "same_month" and (dec.days_before, dec.days_after) == (9, 22)
    assert dec.expected_delta_bp == pytest.approx(25.715909, abs=TOL_BP)
    assert jan.rule_used == "next_month_avg" and jan.days_after == 4
    assert jan.rate_end == pytest.approx(4.315)
    assert jan.expected_delta_bp == pytest.approx(16.784091, abs=TOL_BP)
    assert mar.rate_start == pytest.approx(4.315)
    assert mar.expected_delta_bp == pytest.approx(18.821429, abs=TOL_BP)


def test_late_month_without_next_month_data_uses_formula():
    avg = {(2027, 1): 4.17}
    res = fedwatch_path(date(2027, 1, 2), 4.15, avg, eff("2027-01-27"))
    (jan,) = res.meetings
    assert jan.rule_used == "same_month"
    # (31*4.17 - 27*4.15)/4 = (129.27 - 112.05)/4 = 4.305
    assert jan.rate_end == pytest.approx(4.305)


def test_october_2027_strategy_meeting_is_not_a_decision():
    meetings = load_meetings("fed")
    up = upcoming_decisions(meetings, date(2027, 10, 1))
    assert date(2027, 10, 27) not in {m.decision_date for m in up}
    assert date(2027, 12, 8) not in {m.decision_date for m in meetings}  # no Dec-2027 decision
    effs = {m.decision_date: m.effective_date for m in up}
    # Oct: no meeting -> carry 4.00. Nov 17 effective 18th: N=17, M=13, D=30:
    #   r_end = (30*4.10 - 17*4.00)/13 = 55/13 = 4.2307692 -> +23.0769bp
    avg = {(2027, 10): 4.00, (2027, 11): 4.10}
    res = fedwatch_path(date(2027, 10, 1), 3.95, avg, effs)
    assert [m.decision_date for m in res.meetings] == [date(2027, 11, 17)]
    assert res.meetings[0].rate_start == pytest.approx(4.00)
    assert res.meetings[0].expected_delta_bp == pytest.approx(23.076923, abs=TOL_BP)


def test_effective_on_first_of_month():
    # decision on the 30th, effective the 1st: N=0, so r_end = rbar of that month
    avg = {(2027, 4): 4.00, (2027, 5): 4.20}
    res = fedwatch_path(date(2027, 4, 2), 4.00, avg, {date(2027, 4, 30): date(2027, 5, 1)})
    (m,) = res.meetings
    assert m.days_before == 0 and m.rate_end == pytest.approx(4.20)
    assert m.expected_delta_bp == pytest.approx(20.0, abs=TOL_BP)


def test_missing_coverage_noted():
    res = fedwatch_path(date(2026, 12, 7), 3.89, {(2026, 12): 4.0}, eff("2026-12-09", "2027-01-27"))
    assert len(res.meetings) == 1
    assert any("no futures coverage" in n for n in res.notes)


@pytest.mark.parametrize("delta,expected", [
    (25.715909, {25.0: 1 - 0.02863636, 50.0: 0.02863636}),
    (16.784091, {0.0: 1 - 0.67136364, 25.0: 0.67136364}),
    (-30.0, {-25.0: 0.8, -50.0: 0.2}),
    (0.0, {0.0: 1.0}),
    (50.0, {50.0: 1.0}),
])
def test_two_bucket(delta, expected):
    got = two_bucket(delta)
    assert set(got) == set(expected)
    for k in expected:
        assert got[k] == pytest.approx(expected[k], abs=1e-6)
        assert 0 <= got[k] <= 1
    assert sum(got.values()) == pytest.approx(1.0)


def test_binary_tree_chaining():
    a = {0.0: 0.4, 25.0: 0.6}
    b = {0.0: 0.5, 25.0: 0.5}
    assert convolve(a, b) == pytest.approx({0.0: 0.2, 25.0: 0.5, 50.0: 0.3})
    cum = cumulative_distributions([a, b])
    assert cum[0] == a and sum(cum[1].values()) == pytest.approx(1.0)


def test_spread_and_target_path():
    assert effr_lower_bound_spread([3.89, 3.88], [3.75, 3.75]) == pytest.approx(0.135)
    path = target_upper_path(4.00, [25.0, 16.0])
    assert path[0] == pytest.approx((4.00, 4.25)) and path[1] == pytest.approx((4.25, 4.41))
