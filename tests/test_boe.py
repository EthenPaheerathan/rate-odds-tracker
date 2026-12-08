"""Phase 2 (BoE): OIS path hand cases, workbook/IADB parsers, and the BoE pipeline on fixtures."""
from datetime import date, timedelta
from pathlib import Path

import pytest

from rate_odds.calendars import load_meetings
from rate_odds.config import sources
from rate_odds.derive.ois_path import forward_at, ois_path, overnight_simple, sonia_bank_rate_spread, window_mean_overnight
from rate_odds.fetch.boe_curve import BoeLayoutError, parse_forward_rows, parse_zip, pick_forward_sheet, pick_ois_workbook
from rate_odds.fetch.boe_iadb import IadbError, bank_rate_changes, infer_effective_lag, parse_iadb_csv
from rate_odds.pipeline_boe import BoeInputs, compute_boe, polymarket_boe_meeting

FIX = Path(__file__).parent / "fixtures"
TOL_PCT = 1e-4  # 0.01bp


# ---- ois_path hand cases ---------------------------------------------------------------

def test_overnight_conversion():
    # 365*(exp(0.04/365)-1) = 0.04 + 365*(0.04/365)^2/2 + ... = 0.0400021918
    assert overnight_simple(4.0) == pytest.approx(4.00021918, abs=1e-7)
    assert overnight_simple(4.0) - 4.0 < 0.01  # under 1bp, as CLAUDE.md 3c says


def test_interpolation_is_linear_and_flat_outside():
    ms, rs = [1.0, 2.0, 3.0], [4.0, 3.8, 3.7]
    assert forward_at(ms, rs, 0.2) == 4.0 and forward_at(ms, rs, 9) == 3.7
    assert forward_at(ms, rs, 1.5) == pytest.approx(3.9)


def test_flat_curve_gives_spread_adjusted_rate():
    cd = date(2026, 12, 4)
    ms, rs = [float(m) for m in range(1, 25)], [4.0] * 24
    res = ois_path(cd, ms, rs, {date(2026, 12, 17): date(2026, 12, 17)}, spread=0.05, current_bank_rate=3.95)
    (m,) = res.meetings
    assert m.mean_overnight == pytest.approx(4.00021918, abs=1e-7)
    assert m.expected_rate == pytest.approx(3.95021918, abs=1e-7)
    assert m.expected_delta_bp == pytest.approx(0.0219, abs=0.01)


def test_linear_curve_window_mean():
    # f(m) = 4.0 - 0.1 m. Window = days 30..59 after the curve date; mean t = 44.5 days = 1.463014 months
    # f = 3.8536986; r_on = f + f^2/73000 = 3.8539020
    cd = date(2027, 1, 1)
    ms = [float(m) for m in range(0, 25)]
    rs = [4.0 - 0.1 * m for m in ms]
    got = window_mean_overnight(cd, ms, rs, cd + timedelta(days=30), cd + timedelta(days=60))
    assert got == pytest.approx(3.8539020, abs=TOL_PCT)


def test_chained_meetings_and_horizon():
    cd = date(2026, 12, 4)
    ms, rs = [1.0, 2.0, 3.0], [4.0, 4.0, 3.5]
    effs = {date(2026, 12, 17): date(2026, 12, 17), date(2027, 2, 4): date(2027, 2, 4), date(2027, 6, 17): date(2027, 6, 17)}
    res = ois_path(cd, ms, rs, effs, spread=0.0, current_bank_rate=4.0)
    assert [m.decision_date for m in res.meetings] == [date(2026, 12, 17), date(2027, 2, 4)]
    assert res.meetings[1].previous_rate == res.meetings[0].expected_rate
    assert res.meetings[1].expected_delta_bp < 0
    assert any("beyond the curve" in n for n in res.notes)


def test_spread():
    assert sonia_bank_rate_spread([3.97, 3.96], [4.0, 4.0]) == pytest.approx(-0.035)


# ---- parsers ---------------------------------------------------------------------------

def test_pick_workbook_and_sheet():
    assert pick_ois_workbook(["GLC Nominal.xlsx", "OIS daily data current month.xlsx"]).startswith("OIS")
    with pytest.raises(BoeLayoutError):
        pick_ois_workbook(["GLC Nominal.xlsx"])
    assert pick_forward_sheet(["info", "1. fwds, short end", "2. fwd curve"]) == "1. fwds, short end"
    with pytest.raises(BoeLayoutError):
        pick_forward_sheet(["info", "2. fwd curve"])


def test_parse_zip_fixture():
    curves = parse_zip((FIX / "boe_ois_synthetic.zip").read_bytes())
    assert [c.curve_date for c in curves] == [date(2026, 12, 3), date(2026, 12, 4)]
    c = curves[-1]
    assert c.maturities_months[:3] == [1.0, 2.0, 3.0] and len(c.maturities_months) == 60
    assert c.rates_pct[0] == 4.0 and c.rates_pct[2] == pytest.approx(3.95)
    assert "fwds, short end" in c.source


def test_layout_change_fails_loudly():
    with pytest.raises(BoeLayoutError, match="no maturity header"):
        parse_forward_rows([("title",), (None,), ("text", "a", "b")])


def test_years_header_converted_to_months():
    from datetime import datetime
    rows = [("years:", 0.5, 1.0, 1.5, 2.0, 2.5), (datetime(2026, 12, 4), 4.0, 3.9, 3.8, 3.7, 3.6)]
    (c,) = parse_forward_rows(rows)
    assert c.maturities_months == [6.0, 12.0, 18.0, 24.0, 30.0]


def test_iadb_csv_and_html_guard():
    obs = parse_iadb_csv((FIX / "boe_iadb_synthetic.csv").read_text())
    assert obs[-1].date == date(2026, 12, 4) and obs[-1].bank_rate == 4.0
    assert bank_rate_changes(obs) == [(date(2026, 11, 5), 4.25, 4.0)]
    assert infer_effective_lag(obs, [date(2026, 11, 5), date(2026, 9, 17)]) == {date(2026, 11, 5): 0}
    with pytest.raises(IadbError, match="HTML"):
        parse_iadb_csv("<!DOCTYPE html><html><body>Error</body></html>")
    with pytest.raises(IadbError):
        parse_iadb_csv("foo,bar\n1,2\n")


# ---- pipeline on fixtures --------------------------------------------------------------

@pytest.fixture
def boe_out(fixture_json):
    curve = parse_zip((FIX / "boe_ois_synthetic.zip").read_bytes())[-1]
    rates = parse_iadb_csv((FIX / "boe_iadb_synthetic.csv").read_text())
    inp = BoeInputs(date(2026, 12, 7), load_meetings("boe"), curve, rates, fixture_json("polymarket_boe_events.json"))
    return compute_boe(inp, sources())


def test_polymarket_boe_mapping(fixture_json):
    evs = fixture_json("polymarket_boe_events.json")
    ms = load_meetings("boe")
    regex = sources()["boe"]["polymarket_title_regex"]
    assert polymarket_boe_meeting(evs[0], ms, regex).decision_date == date(2026, 12, 17)
    assert polymarket_boe_meeting(evs[1], ms, regex).decision_date == date(2027, 2, 4)
    assert polymarket_boe_meeting(evs[2], ms, regex) is None


def test_boe_pipeline_rows(boe_out):
    ri = {r["meeting_id"]: r for r in boe_out.rows["rates_implied"]}
    assert list(ri)[:2] == ["BOE-2026-12-17", "BOE-2027-02-04"]
    dec = ri["BOE-2026-12-17"]
    assert dec["rate_before"] == pytest.approx(4.0)
    # curve flat at 4.00 through month 2, SONIA - Bank Rate = -0.03: E ~= 4.0002 + 0.03 -> about +3bp
    assert dec["expected_delta_bp"] == pytest.approx(3.0, abs=0.2)
    feb = ri["BOE-2027-02-04"]
    # Feb window (Feb 4 - Mar 18) is 2.0-3.4 months out, where f falls from 4.00 to about 3.93
    assert -5 < feb["expected_delta_bp"] < -2
    gaps = {(g["venue"], g["meeting_id"]): g for g in boe_out.rows["gaps"]}
    assert ("polymarket", "BOE-2026-12-17") in gaps and ("polymarket", "BOE-2027-02-04") in gaps
    assert all(g["quality"] in ("ok", "low") for g in gaps.values())
    assert "first MPC meeting" in gaps[("polymarket", "BOE-2026-12-17")]["quality_notes"]
    assert not any("IADB shows" in w for w in boe_out.warnings)   # lag 0 matches config


def test_pm_dist_sums(boe_out):
    s = {}
    for r in boe_out.rows["pm_dist"]:
        s[r["meeting_id"]] = s.get(r["meeting_id"], 0) + r["prob_norm"]
    assert s and all(v == pytest.approx(1.0) for v in s.values())


# ---- Kalshi BoE series (KXCBDECISIONENGLAND; shapes verified live 2026-12-08, prices synthetic) ----

def _kalshi_boe_event():
    def mk(suffix, action, bid, ask):
        return {"ticker": f"KXCBDECISIONENGLAND-26DEC17-{suffix}", "custom_strike": {"Action": action},
                "yes_sub_title": action, "occurrence_datetime": "2026-12-17T11:56:00Z",
                "yes_bid_dollars": bid, "yes_ask_dollars": ask, "last_price_dollars": ask,
                "volume_fp": "1000.00", "open_interest_fp": "500.00"}
    return {"event_ticker": "KXCBDECISIONENGLAND-26DEC17", "series_ticker": "KXCBDECISIONENGLAND",
            "markets": [mk("C25P", "Cut more than 25bps", "0.0000", "0.0100"),
                        mk("C25", "Cut 1-25bps", "0.0000", "0.0100"),
                        mk("HOLD", "Maintain current rate", "0.3000", "0.3200"),
                        mk("H25", "Hike 1-25bps", "0.6600", "0.6800"),
                        mk("H25P", "Hike more than 25bps", "0.0000", "0.0100")]}


def test_kalshi_action_buckets():
    from rate_odds.derive.buckets import Bucket, BucketParseError, kalshi_decision_bucket as kb
    assert kb({"Action": "Maintain current rate"}) == Bucket(0, 0)
    assert kb({"Action": "Cut 1-25bps"}) == Bucket(-25, -25)
    assert kb({"Action": "Hike 1-25bps"}) == Bucket(25, 25)
    assert kb({"Action": "Cut more than 25bps"}) == Bucket(None, -50)
    assert kb({"Action": "Hike more than 25bps"}) == Bucket(50, None)
    assert kb({"Cut": ">25"}) == Bucket(None, -50)          # Fed format unchanged
    with pytest.raises(BucketParseError):
        kb({"Action": "Cut 10-20bps"})


def test_kalshi_event_date_fallbacks():
    from rate_odds.fetch.kalshi import event_decision_date
    ev = _kalshi_boe_event()
    assert event_decision_date(ev) == date(2026, 12, 17)                     # occurrence_datetime
    assert event_decision_date({"event_ticker": ev["event_ticker"]}) == date(2026, 12, 17)  # ticker
    assert event_decision_date({"strike_date": "2026-12-09T19:00:00Z"}) == date(2026, 12, 9)
    assert event_decision_date({"event_ticker": "X-ABC"}) is None


def test_boe_pipeline_with_kalshi(fixture_json):
    curve = parse_zip((FIX / "boe_ois_synthetic.zip").read_bytes())[-1]
    rates = parse_iadb_csv((FIX / "boe_iadb_synthetic.csv").read_text())
    inp = BoeInputs(date(2026, 12, 7), load_meetings("boe"), curve, rates,
                    fixture_json("polymarket_boe_events.json"), [_kalshi_boe_event()])
    out = compute_boe(inp, sources())
    gaps = {(g["venue"], g["meeting_id"]): g for g in out.rows["gaps"]}
    k = gaps[("kalshi", "BOE-2026-12-17")]
    # Kalshi mids: hold 0.31, hike25 0.67, others ~0 (empty bids -> last trade) -> E[delta] about +17bp
    assert 10 < k["gap_bp"] + 3.0 < 20
    assert k["cross_venue_bp"] is not None
    assert not any("kalshi" in w and "skipped" in w for w in out.warnings)
