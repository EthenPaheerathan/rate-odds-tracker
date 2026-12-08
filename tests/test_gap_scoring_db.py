import math

import pytest

from rate_odds.compare.gap import adjacent_buckets, cross_venue_bp, gap_bp, gap_pp
from rate_odds.compare.scoring import brier_score, log_score
from rate_odds.derive.buckets import Bucket
from rate_odds.derive.pm_distribution import Quote, build_distribution
from rate_odds.store.db import connect, upsert


def dist(probs):
    bs = [Bucket(None, -50), Bucket(-25, -25), Bucket(0, 0), Bucket(25, 25), Bucket(50, None)]
    return build_distribution([Quote(str(b), b, None, None, p) for b, p in zip(bs, probs)])


def test_gap_bp_and_cross_venue():
    assert gap_bp(10.0, 16.8) == pytest.approx(-6.8)
    assert cross_venue_bp(10.0, 12.5) == pytest.approx(-2.5)
    assert cross_venue_bp(None, 1.0) is None


def test_adjacent_buckets():
    assert adjacent_buckets({0.0: 0.33, 25.0: 0.67}) == (0.0, 25.0)
    assert adjacent_buckets({-25.0: 0.8, -50.0: 0.2}) == (-25.0, -50.0)
    assert adjacent_buckets({25.0: 1.0}) == (0.0, 25.0)


def test_gap_pp_and_tail():
    d = dist([0.01, 0.02, 0.40, 0.55, 0.02])
    g, tail = gap_pp(d, {0.0: 0.33, 25.0: 0.67})
    assert tail == pytest.approx(0.05)
    assert g == pytest.approx((0.55 / 0.95 - 0.67) * 100)
    # 50bp move bucket is open-ended on the PM side
    g2, tail2 = gap_pp(d, {25.0: 0.9, 50.0: 0.1})
    assert g2 == pytest.approx((0.02 / 0.57 - 0.1) * 100) and tail2 == pytest.approx(0.43)


def test_scores():
    p = {0.0: 0.3, 25.0: 0.7}
    assert brier_score(p, 25.0) == pytest.approx(0.09 + 0.09)
    assert log_score(p, 25.0) == pytest.approx(math.log(0.7))
    assert log_score(p, -25.0) == pytest.approx(math.log(1e-4))   # floor changed to 1e-4


def test_upsert_is_idempotent(tmp_path):
    con = connect(tmp_path / "x.sqlite")
    row = {"asof_date": "2026-12-07", "cb": "fed", "meeting_id": "FED-2026-12-09", "venue": "kalshi",
           "gap_bp": 1.0, "gap_pp": None, "tail_mass_pm": None, "cross_venue_bp": None}
    upsert(con, "gaps", [row])
    upsert(con, "gaps", [{**row, "gap_bp": 2.0}])
    rows = con.execute("SELECT gap_bp FROM gaps").fetchall()
    assert [r[0] for r in rows] == [2.0]
