"""End-to-end compute() on fixtures: no network."""
from datetime import date

import pytest

from rate_odds.calendars import load_meetings
from rate_odds.config import sources
from rate_odds.fetch.nyfed import parse_effr
from rate_odds.pipeline import Inputs, compute, summary

ZQ = {(2026, 12): (95.9275, False), (2027, 1): (95.83, False), (2027, 2): (95.685, False), (2027, 3): (95.60, False)}


@pytest.fixture
def out(fixture_json):
    k = fixture_json("kalshi_fed_events.json")
    inp = Inputs(
        asof=date(2026, 12, 7),
        meetings=load_meetings("fed"),
        effr=parse_effr(fixture_json("nyfed_effr_search.json")),
        zq_close=ZQ,
        kalshi_decision_events=k["decision"],
        kalshi_ladder_events=k["ladder"],
        polymarket_events=fixture_json("polymarket_fed_events.json"),
    )
    return compute(inp, sources())


def test_rates_rows(out):
    ri = {r["meeting_id"]: r for r in out.rows["rates_implied"]}
    assert list(ri) == ["FED-2026-12-09", "FED-2027-01-27", "FED-2027-03-17"]
    assert ri["FED-2026-12-09"]["expected_delta_bp"] == pytest.approx(25.7159, abs=0.01)
    assert ri["FED-2027-01-27"]["rule_used"] == "next_month_avg"
    assert ri["FED-2026-12-09"]["rate_before"] == pytest.approx(4.00)


def test_unmatched_kalshi_events_are_skipped_and_logged(out):
    w = "\n".join(out.warnings)
    assert "KXFEDDECISION-27OCT" in w and "KXFEDDECISION-27DEC" in w
    venues = {(r["venue"], r["meeting_id"]) for r in out.rows["pm_dist"]}
    assert not any("2027-10" in m or "2027-12" in m for _, m in venues)


def test_pm_dists_sum_to_one(out):
    sums = {}
    for r in out.rows["pm_dist"]:
        sums.setdefault((r["venue"], r["meeting_id"]), 0.0)
        sums[(r["venue"], r["meeting_id"])] += r["prob_norm"]
    assert sums and all(s == pytest.approx(1.0) for s in sums.values())


def test_gaps_for_every_covered_meeting(out):
    g = {(r["venue"], r["meeting_id"]): r for r in out.rows["gaps"]}
    for venue in ("kalshi", "polymarket", "kalshi_kxfed"):
        assert (venue, "FED-2026-12-09") in g
        assert (venue, "FED-2027-01-27") in g
    dec = g[("kalshi", "FED-2026-12-09")]
    assert dec["cross_venue_bp"] is not None and dec["gap_pp"] is not None
    assert "violation" in "\n".join(out.warnings)  # synthetic KXFED-27JAN ladder has one
    assert "FED-2026-12-09" in summary(out)


def test_every_gap_has_a_quality_label(out):
    assert all(r["quality"] in ("ok", "low") for r in out.rows["gaps"])
    g = {(r["venue"], r["meeting_id"]): r for r in out.rows["gaps"]}
    # synthetic Dec books are tight: ok. Synthetic Jan Polymarket has one empty book side -> last trade, small mass: ok
    assert g[("kalshi", "FED-2026-12-09")]["quality"] == "ok"
    assert g[("polymarket", "FED-2027-01-27")]["quality"] == "ok"


def test_ladder_taint_propagates(fixture_json):
    cfg = {**sources(), "quality": {"max_ladder_violations": 0}}
    k = fixture_json("kalshi_fed_events.json")
    inp = Inputs(date(2026, 12, 7), load_meetings("fed"), parse_effr(fixture_json("nyfed_effr_search.json")),
                 ZQ, [], k["ladder"], [])
    g = {r["meeting_id"]: r for r in compute(inp, cfg).rows["gaps"] if r["venue"] == "kalshi_kxfed"}
    assert g["FED-2026-12-09"]["quality"] == "ok"
    assert g["FED-2027-01-27"]["quality"] == "low"
    assert "out of order" in g["FED-2027-01-27"]["quality_notes"]
