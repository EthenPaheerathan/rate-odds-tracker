"""Accuracy scoring from stored snapshots (no network)."""
from datetime import date

import pytest

from rate_odds.accuracy import compute_scores, outcome_rows
from rate_odds.calendars import load_meetings
from rate_odds.config import sources
from rate_odds.fetch.nyfed import parse_effr
from rate_odds.pipeline import Inputs, compute
from rate_odds.store.db import connect, upsert

ZQ = {(2026, 12): (95.9275, False), (2027, 1): (95.83, False), (2027, 2): (95.685, False), (2027, 3): (95.60, False)}


def _store(con, inp):
    for t, rs in compute(inp, sources()).rows.items():
        upsert(con, t, rs)


def test_compute_without_futures_still_gives_pm_rows(fixture_json):
    k = fixture_json("kalshi_fed_events.json")
    inp = Inputs(date(2026, 12, 7), load_meetings("fed"), parse_effr(fixture_json("nyfed_effr_search.json")),
                 {}, k["decision"], k["ladder"], fixture_json("polymarket_fed_events.json"))
    out = compute(inp, sources())
    assert not out.rows["rates_implied"] and out.rows["pm_dist"] and not out.rows["gaps"]


def test_scores_from_snapshots(tmp_path, fixture_json):
    con = connect(tmp_path / "x.sqlite")
    k = fixture_json("kalshi_fed_events.json")
    effr = parse_effr(fixture_json("nyfed_effr_search.json"))
    _store(con, Inputs(date(2026, 12, 8), load_meetings("fed"), effr, ZQ, k["decision"], k["ladder"],
                       fixture_json("polymarket_fed_events.json")))
    upsert(con, "outcomes", outcome_rows("fed", {"FED-2026-12-09": -25.0}, "test"))
    rows = compute_scores(con, "fed")
    by = {(r["source"], r["horizon_days"]): r for r in rows}
    assert ("rates", 1) in by and ("kalshi", 1) in by and ("polymarket", 1) in by
    assert ("rates", 7) not in by                                  # no snapshot a week before
    for r in rows:
        assert 0 <= r["prob_actual"] <= 1 and 0 <= r["brier"] <= 2
        assert r["error_bp"] == pytest.approx(r["expected_delta_bp"] + 25.0)
    upsert(con, "scores", rows)
    upsert(con, "scores", rows)                                    # idempotent
    assert con.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == len(rows)
