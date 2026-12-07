"""SQLite store at data/rate_odds.sqlite. Schema per CLAUDE.md section 4; all writes are upserts."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable, Mapping

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
  cb TEXT NOT NULL, meeting_id TEXT NOT NULL, decision_date TEXT NOT NULL,
  effective_date TEXT NOT NULL, status TEXT NOT NULL, source_url TEXT, retrieved_on TEXT,
  PRIMARY KEY (cb, meeting_id)
);
CREATE TABLE IF NOT EXISTS pm_quotes (
  ts_utc TEXT NOT NULL, venue TEXT NOT NULL, cb TEXT NOT NULL, meeting_id TEXT NOT NULL,
  market_id TEXT NOT NULL, outcome_label TEXT, delta_bp_low REAL, delta_bp_high REAL,
  yes_bid REAL, yes_ask REAL, last REAL, volume REAL, open_interest REAL, raw_path TEXT,
  PRIMARY KEY (ts_utc, venue, market_id)
);
CREATE TABLE IF NOT EXISTS pm_dist (
  asof_date TEXT NOT NULL, venue TEXT NOT NULL, cb TEXT NOT NULL, meeting_id TEXT NOT NULL,
  bucket_bp REAL NOT NULL, prob_norm REAL, prob_raw REAL, overround REAL, expected_delta_bp REAL,
  PRIMARY KEY (asof_date, venue, cb, meeting_id, bucket_bp)
);
CREATE TABLE IF NOT EXISTS rates_inputs (
  asof_date TEXT NOT NULL, source TEXT NOT NULL, instrument TEXT NOT NULL,
  contract_or_tenor TEXT NOT NULL, value REAL, unit TEXT, stale_flag INTEGER DEFAULT 0,
  PRIMARY KEY (asof_date, source, instrument, contract_or_tenor)
);
CREATE TABLE IF NOT EXISTS rates_implied (
  asof_date TEXT NOT NULL, cb TEXT NOT NULL, meeting_id TEXT NOT NULL, method TEXT NOT NULL,
  rate_before REAL, rate_after_exp REAL, expected_delta_bp REAL, p_buckets_json TEXT, rule_used TEXT,
  PRIMARY KEY (asof_date, cb, meeting_id, method)
);
CREATE TABLE IF NOT EXISTS gaps (
  asof_date TEXT NOT NULL, cb TEXT NOT NULL, meeting_id TEXT NOT NULL, venue TEXT NOT NULL,
  gap_bp REAL, gap_pp REAL, tail_mass_pm REAL, cross_venue_bp REAL,
  quality TEXT, quality_notes TEXT,
  PRIMARY KEY (asof_date, cb, meeting_id, venue)
);
CREATE TABLE IF NOT EXISTS outcomes (
  cb TEXT NOT NULL, meeting_id TEXT NOT NULL, actual_delta_bp REAL, source_url TEXT,
  PRIMARY KEY (cb, meeting_id)
);
"""

# Columns added after the first release: older databases get them via ALTER TABLE.
MIGRATIONS = {
    "gaps": {"quality": "TEXT", "quality_notes": "TEXT"},
}

TABLES = ("meetings", "pm_quotes", "pm_dist", "rates_inputs", "rates_implied", "gaps", "outcomes")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def _migrate(con: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.commit()


def upsert(con: sqlite3.Connection, table: str, rows: Iterable[Mapping]) -> int:
    if table not in TABLES:
        raise ValueError(f"unknown table {table}")
    rows = list(rows)
    if not rows:
        return 0
    cols = list(rows[0].keys())
    sql = f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
    with con:
        con.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
    return len(rows)
