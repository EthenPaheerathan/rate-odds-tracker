from datetime import date

import pytest

from rate_odds import dashboard_data as dd
from rate_odds.calendars import load_meetings
from rate_odds.config import sources
from rate_odds.fetch.nyfed import parse_effr
from rate_odds.pipeline import Inputs, compute
from rate_odds.store.db import connect, upsert

ZQ = {(2026, 12): (95.9275, False), (2027, 1): (95.83, False), (2027, 2): (95.685, False), (2027, 3): (95.60, True)}


@pytest.fixture
def con(tmp_path, fixture_json):
    k = fixture_json("kalshi_fed_events.json")
    c = connect(tmp_path / "db.sqlite")
    for day in (date(2026, 12, 4), date(2026, 12, 7)):
        out = compute(Inputs(day, load_meetings("fed"), parse_effr(fixture_json("nyfed_effr_search.json")), ZQ,
                             k["decision"], k["ladder"], fixture_json("polymarket_fed_events.json")),
                      {**sources(), "quality": {"max_ladder_violations": 0}})
        for t, rs in out.rows.items():
            upsert(c, t, rs)
    return c


def test_bucket_names():
    assert dd.bucket_name(0) == "Hold" and dd.bucket_name(25) == "Hike 25" and dd.bucket_name(-50) == "Cut 50"


def test_meeting_table(con):
    assert dd.latest_asof(con) == "2026-12-07"
    t = dd.meeting_table(con, "2026-12-07")
    assert list(t["Meeting"])[:2] == ["2026-12-09", "2027-01-27"]
    dec = t[t.Meeting == "2026-12-09"].iloc[0]
    assert dec["Days away"] == 2
    assert dec["Rates E[change] bp"] == pytest.approx(25.7159, abs=0.01)
    assert "Hike 25" in dec["Rates-market odds"]
    assert dec["kalshi: confidence"] == "ok"


def test_bucket_probs_and_history(con):
    p = dd.bucket_probs(con, "2026-12-07", "FED-2026-12-09")
    assert set(p.Source) == {"Fed funds futures", "Kalshi (decision buckets)", "Polymarket"}
    for _, grp in p.groupby("Source"):
        assert grp.Probability.sum() == pytest.approx(1.0)
    h_all = dd.gap_history(con, include_low=True)
    h_ok = dd.gap_history(con, include_low=False)
    assert len(h_all) > len(h_ok)            # the low-confidence ladder rows are filtered out
    assert set(h_ok.asof_date.dt.date.astype(str)) == {"2026-12-04", "2026-12-07"}
    assert len(dd.low_confidence(con, "2026-12-07")) >= 1
    assert dd.stale_inputs(con, "2026-12-07") == ["ZQH27.CBT"]


def test_boe_rows_in_dashboard(tmp_path, fixture_json):
    from pathlib import Path
    from rate_odds.fetch.boe_curve import parse_zip
    from rate_odds.fetch.boe_iadb import parse_iadb_csv
    from rate_odds.pipeline_boe import BoeInputs, compute_boe
    fix = Path(__file__).parent / "fixtures"
    c = connect(tmp_path / "b.sqlite")
    out = compute_boe(BoeInputs(date(2026, 12, 7), load_meetings("boe"),
                                parse_zip((fix / "boe_ois_synthetic.zip").read_bytes())[-1],
                                parse_iadb_csv((fix / "boe_iadb_synthetic.csv").read_text()),
                                fixture_json("polymarket_boe_events.json")), sources())
    for t, rs in out.rows.items():
        upsert(c, t, rs)
    assert dd.available_cbs(c) == ["boe"]
    t = dd.meeting_table(c, "2026-12-07", "boe")
    assert t.iloc[0]["Meeting"] == "2026-12-17" and "polymarket: gap bp" in t.columns
    p = dd.bucket_probs(c, "2026-12-07", "BOE-2026-12-17", "boe")
    assert "OIS curve" in set(p.Source)
    assert len(dd.gap_history(c, include_low=True, cb="boe")) == 2
