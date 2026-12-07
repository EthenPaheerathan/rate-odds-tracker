import pytest

from rate_odds.derive.buckets import Bucket
from rate_odds.derive.pm_distribution import (
    Quote, build_distribution, isotonic_decreasing, ladder_to_distribution, pick_price,
)


def test_pick_price_rules():
    assert pick_price(0.40, 0.44, 0.5).price == pytest.approx(0.42)
    p = pick_price(0.30, 0.45, 0.41)
    assert p.source == "last" and p.flagged and p.price == 0.41
    assert pick_price(None, 0.02, 0.01).source == "last"
    assert pick_price(None, None, None).source == "missing"


def make(prices):
    buckets = [Bucket(None, -50), Bucket(-25, -25), Bucket(0, 0), Bucket(25, 25), Bucket(50, None)]
    return [Quote(str(b), b, bid, ask, last) for b, (bid, ask, last) in zip(buckets, prices)]


def test_normalisation_and_expectation():
    q = make([(0.01, 0.02, None), (0.02, 0.03, None), (0.40, 0.44, None), (0.50, 0.54, None), (0.02, 0.03, None)])
    d = build_distribution(q)
    assert d.overround == pytest.approx(0.015 + 0.025 + 0.42 + 0.52 + 0.025)
    assert sum(d.prob_norm) == pytest.approx(1.0)
    assert all(0 <= p <= 1 for p in d.prob_norm)
    raw_e = -50 * 0.015 - 25 * 0.025 + 25 * 0.52 + 50 * 0.025
    assert d.expected_delta_bp == pytest.approx(raw_e / d.overround)
    assert not d.flags


def test_open_bucket_sensitivity_changes_expectation():
    q = make([(0.10, 0.12, None), (0.2, 0.22, None), (0.4, 0.42, None), (0.2, 0.22, None), (0.04, 0.06, None)])
    assert build_distribution(q, 75).expected_delta_bp < build_distribution(q, 50).expected_delta_bp


def test_overround_flag():
    q = make([(0.3, 0.32, None)] * 5)
    assert any("overround" in f for f in build_distribution(q).flags)


def test_isotonic():
    fit, v = isotonic_decreasing([0.9, 0.5, 0.6, 0.1])
    assert v == 1 and fit == pytest.approx([0.9, 0.55, 0.55, 0.1])
    assert isotonic_decreasing([0.9, 0.5])[1] == 0


def test_ladder():
    # S(3.75)=0.97, S(4.00)=0.955, S(4.25)=0.015
    lad = ladder_to_distribution([4.25, 3.75, 4.00], [0.015, 0.97, 0.955])
    assert lad.upper_bounds == [3.75, 4.00, 4.25, 4.50]
    assert lad.probs == pytest.approx([0.03, 0.015, 0.94, 0.015])
    assert lad.expected_upper == pytest.approx(3.75 * 0.03 + 4.0 * 0.015 + 4.25 * 0.94 + 4.5 * 0.015)
    assert lad.violations == 0
    assert ladder_to_distribution([4.0, 4.25], [0.3, 0.4]).violations == 1
