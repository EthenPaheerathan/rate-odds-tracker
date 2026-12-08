from datetime import date

import pytest

from rate_odds.calendars import load_meetings
from rate_odds.compare.fedwatch_check import compare, load_manual, parse_range_upper, report, run_checks
from rate_odds.config import sources
from rate_odds.fetch.nyfed import parse_effr
from rate_odds.pipeline import Inputs, compute
from rate_odds.store.db import connect, upsert

ZQ = {(2026, 12): (95.9275, False), (2027, 1): (95.83, False), (2027, 2): (95.685, False), (2027, 3): (95.60, False)}


def test_parse_range():
    assert parse_range_upper("375-400") == 4.00
    assert parse_range_upper("3.75-4.00") == 4.00
    assert parse_range_upper("3.75% - 4.00%") == 4.00
    with pytest.raises(ValueError):
        parse_range_upper("400")


def test_compare():
    rows, mx = compare({4.0: 0.03, 4.25: 0.97}, {4.0: 0.0, 4.25: 0.97, 4.5: 0.03})
    assert [r[0] for r in rows] == [4.0, 4.25, 4.5] and mx == pytest.approx(3.0)


def test_end_to_end(tmp_path, fixture_json):
    con = connect(tmp_path / "db.sqlite")
    out = compute(Inputs(date(2026, 12, 7), load_meetings("fed"), parse_effr(fixture_json("nyfed_effr_search.json")),
                         ZQ), sources())
    for t, rs in out.rows.items():
        upsert(con, t, rs)
    # ours: Dec +25.72bp -> 25bp 97.1%, 50bp 2.9% (upper 4.25 / 4.50). Jan cumulative from the tree.
    csv = tmp_path / "m.csv"
    csv.write_text("# comment\ndate,meeting,target_range,cme_pct\n"
                   "2026-12-07,2026-12-09,400-425,96.0\n2026-12-07,2026-12-09,425-450,4.0\n"
                   "2026-12-07,2027-01-27,400-425,40.0\n2026-12-07,2027-01-27,425-450,60.0\n"
                   "2026-12-06,2026-12-09,400-425,100\n")
    checks, problems = run_checks(con, load_manual(csv))
    dec = next(c for c in checks if c.meeting == "2026-12-09")
    assert dec.meeting_index == 0 and dec.tolerance_pp == 3.0
    assert dec.max_diff_pp == pytest.approx(1.14, abs=0.05) and dec.passed
    jan = next(c for c in checks if c.meeting == "2027-01-27")
    assert jan.meeting_index == 1 and not jan.passed   # our Jan mass sits on 4.50, CME's made-up numbers don't
    assert any("no Fed run stored" in p for p in problems)
    text = report(checks, problems)
    assert "PASS" in text and "FAIL" in text and "Summary: 1/2" in text
