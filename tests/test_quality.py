import sqlite3

from rate_odds.compare.quality import QualityInputs, assess
from rate_odds.store.db import connect, upsert


def test_clean_gap_is_ok():
    assert assess(QualityInputs("kalshi", -3.0, overround=1.01, last_trade_mass=0.02)) == ("ok", [])


def test_each_rule_marks_low():
    cases = [
        QualityInputs("kalshi", -3.0, overround=1.25),
        QualityInputs("kalshi", -3.0, overround=1.0, last_trade_mass=0.3),
        QualityInputs("kalshi_kxfed", -3.0, ladder_violations=7),
        QualityInputs("kalshi_kxfed", -3.0, ladder_violations=0, ladder_last_trade_share=0.8),
        QualityInputs("kalshi_kxfed", -3.0, ladder_violations=0, upstream_low=True),
        QualityInputs("kalshi_kxfed", -44.5, ladder_violations=0),
    ]
    for q in cases:
        label, notes = assess(q)
        assert label == "low" and notes, q


def test_thresholds_from_config():
    q = QualityInputs("kalshi_kxfed", -3.0, ladder_violations=3)
    assert assess(q)[0] == "low"
    assert assess(q, thresholds={"max_ladder_violations": 5})[0] == "ok"


def test_old_database_gets_new_columns(tmp_path):
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE gaps (asof_date TEXT NOT NULL, cb TEXT NOT NULL, meeting_id TEXT NOT NULL, "
                "venue TEXT NOT NULL, gap_bp REAL, gap_pp REAL, tail_mass_pm REAL, cross_venue_bp REAL, "
                "PRIMARY KEY (asof_date, cb, meeting_id, venue))")
    con.commit()
    con.close()
    con = connect(path)
    upsert(con, "gaps", [{"asof_date": "2026-12-07", "cb": "fed", "meeting_id": "m", "venue": "kalshi",
                          "gap_bp": 1.0, "gap_pp": None, "tail_mass_pm": None, "cross_venue_bp": None,
                          "quality": "ok", "quality_notes": None}])
    assert con.execute("SELECT quality FROM gaps").fetchone()[0] == "ok"
