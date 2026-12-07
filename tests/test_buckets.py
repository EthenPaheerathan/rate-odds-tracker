import pytest

from rate_odds.derive.buckets import (
    Bucket, BucketParseError, bucket_for_value, kalshi_decision_bucket, polymarket_label_bucket,
)


@pytest.mark.parametrize("strike,expected", [
    ({"Hike": "0"}, Bucket(0, 0)),
    ({"Cut": "25"}, Bucket(-25, -25)),
    ({"Cut": ">25"}, Bucket(None, -50)),
    ({"Hike": "25"}, Bucket(25, 25)),
    ({"Hike": ">25"}, Bucket(50, None)),
])
def test_kalshi_custom_strike(strike, expected):
    assert kalshi_decision_bucket(strike) == expected


def test_kalshi_rules_fallback():
    r = "If the Federal Reserve does a Cut of >25bps on December 09, 2026, then the market resolves to Yes."
    assert kalshi_decision_bucket(None, r) == Bucket(None, -50)
    assert kalshi_decision_bucket(None, "If the Federal Reserve does a Hike of 0bps on X") == Bucket(0, 0)
    with pytest.raises(BucketParseError):
        kalshi_decision_bucket(None, "Will the Fed do something?")


@pytest.mark.parametrize("label,expected", [
    ("No change", Bucket(0, 0)),
    ("25 bps decrease", Bucket(-25, -25)),
    ("50+ bps decrease", Bucket(None, -50)),
    ("25 bps increase", Bucket(25, 25)),
    ("50+ bps increase", Bucket(50, None)),
    ("75+ bps decrease", Bucket(None, -75)),
])
def test_polymarket_labels(label, expected):
    assert polymarket_label_bucket(label) == expected


def test_polymarket_bad_label():
    with pytest.raises(BucketParseError):
        polymarket_label_bucket("Hike-Pause-Hike")


def test_values_and_sensitivity():
    assert Bucket(None, -50).value(50) == -50 and Bucket(None, -50).value(75) == -75
    assert Bucket(50, None).value(50) == 50 and Bucket(25, 25).value() == 25
    bs = [Bucket(None, -50), Bucket(-25, -25), Bucket(0, 0), Bucket(25, 25), Bucket(50, None)]
    assert bucket_for_value(bs, -75) == 0 and bucket_for_value(bs, 0) == 2 and bucket_for_value(bs, 10) is None
