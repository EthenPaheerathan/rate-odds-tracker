"""Pure functions behind the accuracy, risk-premium, frictions and lead/lag views."""

import math
from datetime import date

import pytest

from rate_odds.calendars import Meeting
from rate_odds.compare import frictions as fr
from rate_odds.compare import leadlag as ll
from rate_odds.compare import scoring as sc
from rate_odds.compare.outcomes import outcomes_from_series
from rate_odds.derive import premium as pr


# ---- scoring ---------------------------------------------------------------------------

def test_resolve_key_exact_and_tail():
    probs = {-50.0: 0.1, -25.0: 0.6, 0.0: 0.3}
    assert sc.resolve_key(probs, -25) == -25.0
    assert sc.resolve_key(probs, -75) == -50.0      # open-ended "50+" bucket
    assert sc.resolve_key(probs, 25) is None        # nobody priced a hike


def test_brier_and_log():
    probs = {-25.0: 0.8, 0.0: 0.2}
    assert sc.brier_score(probs, -25) == pytest.approx(0.2 ** 2 + 0.2 ** 2)
    assert sc.brier_score(probs, 0) == pytest.approx(0.8 ** 2 + 0.8 ** 2)
    assert sc.brier_score({0.0: 1.0}, 25) == pytest.approx(2.0)          # worst case
    assert sc.log_score(probs, -25) == pytest.approx(math.log(0.8))
    assert sc.log_score(probs, 25) == pytest.approx(math.log(1e-4))


def test_score_error_sign():
    s = sc.score({-25.0: 0.5, 0.0: 0.5}, 0)
    assert s.expected_delta_bp == pytest.approx(-12.5)
    assert s.error_bp == pytest.approx(-12.5)       # expected a lower rate than happened


def test_pick_snapshot():
    av = ["2026-12-01", "2026-12-07", "2026-12-08"]
    assert sc.pick_snapshot(av, "2026-12-09", 1) == "2026-12-08"
    assert sc.pick_snapshot(av, "2026-12-09", 7) == "2026-12-01"   # Dec 2 wanted, Dec 1 within tolerance
    assert sc.pick_snapshot(av, "2026-12-09", 7, tolerance_days=0) is None
    assert sc.pick_snapshot(av, "2026-12-09", 30) is None


def test_outcomes_from_series():
    ms = [Meeting("fed", date(2026, 10, 28), "held", "", "", 1),
          Meeting("fed", date(2026, 12, 9), "confirmed", "", "", 1)]
    series = [(date(2026, 10, 27), 4.00), (date(2026, 10, 28), 4.00), (date(2026, 10, 29), 3.75),
              (date(2026, 12, 8), 3.75)]
    out = outcomes_from_series(series, ms, date(2026, 12, 8))
    assert out == {"FED-2026-10-28": pytest.approx(-25.0)}       # Dec not decided yet


def test_outcomes_boe_same_day():
    ms = [Meeting("boe", date(2026, 11, 5), "held", "", "", 0)]
    series = [(date(2026, 11, 4), 3.75), (date(2026, 11, 5), 4.0)]
    assert outcomes_from_series(series, ms, date(2026, 12, 8)) == {"BOE-2026-11-05": pytest.approx(25.0)}


# ---- premium ---------------------------------------------------------------------------

def test_cumulative_premium_interpolation():
    assert pr.cumulative_premium_bp(0)[0] == 0
    assert pr.cumulative_premium_bp(1)[0] == pytest.approx(2.9)
    assert pr.cumulative_premium_bp(1.5)[0] == pytest.approx((2.9 + 6.3) / 2)
    v, extra = pr.cumulative_premium_bp(8)
    assert extra and v == pytest.approx(30.7 + 2 * (30.7 - 23.2))
    assert pr.cumulative_premium_bp(20)[0] == pr.cumulative_premium_bp(12)[0]   # held flat
    assert pr.cumulative_premium_bp(3, scale=0)[0] == 0


def test_adjust_path_increments_sum_to_cumulative():
    asof = date(2026, 12, 8)
    ms = [("A", date(2026, 12, 10), -10.0), ("B", date(2027, 1, 28), -5.0), ("C", date(2027, 3, 18), 0.0)]
    out = pr.adjust_path(asof, ms)
    total = sum(x.premium_bp for x in out)
    assert total == pytest.approx(pr.cumulative_premium_bp(out[-1].horizon_months)[0])
    assert all(x.premium_bp >= 0 for x in out)
    assert out[0].adjusted_delta_bp == pytest.approx(-10.0 - out[0].premium_bp)


def test_share_explained():
    assert pr.share_explained(-10, 10) == pytest.approx(1.0)
    assert pr.share_explained(-10, 4) == pytest.approx(0.4)
    assert pr.share_explained(10, 4) == 0.0            # premium pushes the other way
    assert pr.share_explained(0, 4) is None


# ---- frictions -------------------------------------------------------------------------

def test_fees():
    assert fr.fee_per_contract(0.5, 0.07) == pytest.approx(0.0175)
    assert fr.fee_per_contract(0.0, 0.07) == 0
    assert fr.bucket_cost(0.30, 0.32, None, 0.07) == pytest.approx(0.01 + 0.07 * 0.31 * 0.69)
    assert fr.bucket_cost(None, 0.01, 0.01, 0.07) == pytest.approx(0.05 + 0.07 * 0.01 * 0.99)


def test_friction_band():
    # hold 0.3 / cut 0.7, both 2c wide, E = -17.5
    b = [(0.0, 0.3, 0.29, 0.31, None), (-25.0, 0.7, 0.69, 0.71, None)]
    band = fr.friction_band(b, 0.0)
    assert band.band_bp == pytest.approx(0.01 * 17.5 + 0.01 * 7.5)
    assert fr.within_frictions(0.2, band.band_bp) is True
    assert fr.within_frictions(5, band.band_bp) is False
    assert fr.within_frictions(None, 1) is None


# ---- lead / lag ------------------------------------------------------------------------

def test_event_response_half_time():
    t0 = 1_000_000.0
    h = 3600
    futures = [(t0 - h, 0.0), (t0 + 0.5 * h, -8.0), (t0 + 2 * h, -10.0), (t0 + 24 * h, -10.0)]
    pm = [(t0 - h, 0.0), (t0 + h, -2.0), (t0 + 3 * h, -6.0), (t0 + 24 * h, -10.0)]
    rf, rp = ll.event_response(futures, t0), ll.event_response(pm, t0)
    assert rf.move_bp == pytest.approx(-10) and rf.t_half_h == pytest.approx(0.5)
    assert rp.t_half_h == pytest.approx(3.0)
    assert ll.lead_hours(rf.t_half_h, rp.t_half_h) == pytest.approx(2.5)   # futures first


def test_event_response_no_move():
    t0 = 0.0
    r = ll.event_response([(-3600, 1.0), (3600, 1.5)], t0)
    assert r.material is False and r.t_half_h is None


def test_best_lag():
    a = [0, 0, -5, 0, 0, 0, 0, 0]
    b = [0, 0, 0, 0, -5, 0, 0, 0]
    assert ll.best_lag(a, b)[0] == 2
    assert ll.best_lag([0] * 8, b) is None
