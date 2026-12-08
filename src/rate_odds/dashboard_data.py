"""Read-only queries behind the Streamlit dashboard (app/streamlit_app.py).

Kept separate from the app so they can be unit-tested without Streamlit.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date

import pandas as pd

VENUE_NAMES = {
    "kalshi": "Kalshi (decision buckets)",
    "polymarket": "Polymarket",
    "kalshi_kxfed": "Kalshi (rate ladder)",
}


SHORT_NAMES = {"kalshi": "Kalshi", "polymarket": "Polymarket", "kalshi_kxfed": "Kalshi ladder"}


def bucket_name(bp: float) -> str:
    bp = round(bp)
    if bp == 0:
        return "Hold"
    return f"{'Hike' if bp > 0 else 'Cut'} {abs(bp)}"


RATES_SOURCE = {"fed": "Fed funds futures", "boe": "OIS curve"}
CB_NAMES = {"fed": "Federal Reserve", "boe": "Bank of England"}


def latest_asof(con: sqlite3.Connection, cb: str = "fed") -> str | None:
    row = con.execute("SELECT MAX(asof_date) FROM rates_implied WHERE cb = ?", (cb,)).fetchone()
    return row[0] if row else None


def asof_dates(con: sqlite3.Connection, cb: str = "fed") -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT DISTINCT asof_date FROM rates_implied WHERE cb = ? ORDER BY asof_date DESC", (cb,))]


def available_cbs(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute("SELECT DISTINCT cb FROM rates_implied ORDER BY cb DESC")]


def _df(con: sqlite3.Connection, sql: str, params: tuple = ()) -> pd.DataFrame:
    return pd.read_sql_query(sql, con, params=params)


def meeting_table(con: sqlite3.Connection, asof: str, cb: str = "fed") -> pd.DataFrame:
    """One row per upcoming FOMC meeting: futures view, each venue's view, and the gap."""
    rates = _df(con, "SELECT meeting_id, rate_before, rate_after_exp, expected_delta_bp, p_buckets_json, rule_used "
                     "FROM rates_implied WHERE asof_date = ? AND cb = ?", (asof, cb))
    pm = _df(con, "SELECT DISTINCT venue, meeting_id, expected_delta_bp, overround FROM pm_dist "
                  "WHERE asof_date = ? AND cb = ? AND expected_delta_bp IS NOT NULL", (asof, cb))
    gaps = _df(con, "SELECT meeting_id, venue, gap_bp, quality, quality_notes FROM gaps "
                    "WHERE asof_date = ? AND cb = ?", (asof, cb))
    meetings = _df(con, "SELECT meeting_id, decision_date FROM meetings WHERE cb = ? AND status != 'no_decision'", (cb,))
    ids = sorted(set(rates.meeting_id) | set(pm.meeting_id))
    out = []
    for mid in ids:
        dd = meetings.loc[meetings.meeting_id == mid, "decision_date"]
        d = dd.iloc[0] if len(dd) else mid.split("-", 1)[1]
        row: dict = {"Meeting": d, "Days away": (date.fromisoformat(d) - date.fromisoformat(asof)).days}
        r = rates[rates.meeting_id == mid]
        if len(r):
            r = r.iloc[0]
            probs = json.loads(r.p_buckets_json)["per_meeting"]
            row["Rate before"] = r.rate_before
            row["Rates E[change] bp"] = r.expected_delta_bp
            row["Rates-market odds"] = " / ".join(f"{bucket_name(float(k))} {v:.0%}" for k, v in
                                             sorted(probs.items(), key=lambda kv: float(kv[0])))
        for venue in VENUE_NAMES:
            p = pm[(pm.venue == venue) & (pm.meeting_id == mid)]
            if len(p):
                row[f"{venue}: E[change] bp"] = p.iloc[0].expected_delta_bp
            g = gaps[(gaps.venue == venue) & (gaps.meeting_id == mid)]
            if len(g):
                row[f"{venue}: gap bp"] = g.iloc[0].gap_bp
                row[f"{venue}: confidence"] = g.iloc[0].quality or "ok"
        out.append(row)
    return pd.DataFrame(out)


def bucket_probs(con: sqlite3.Connection, asof: str, meeting_id: str, cb: str = "fed") -> pd.DataFrame:
    """Probability of each outcome at one meeting, futures vs each prediction-market venue."""
    rows = []
    r = con.execute("SELECT p_buckets_json FROM rates_implied WHERE asof_date = ? AND meeting_id = ?",
                    (asof, meeting_id)).fetchone()
    if r:
        for k, v in json.loads(r[0])["per_meeting"].items():
            rows.append({"Outcome bp": float(k), "Source": RATES_SOURCE.get(cb, "Rates market"), "Probability": v})
    for venue, bp, p in con.execute(
            "SELECT venue, bucket_bp, prob_norm FROM pm_dist WHERE asof_date = ? AND meeting_id = ? "
            "AND venue IN ('kalshi', 'polymarket')", (asof, meeting_id)):
        rows.append({"Outcome bp": bp, "Source": VENUE_NAMES[venue], "Probability": p})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["Outcome"] = df["Outcome bp"].map(bucket_name)
    return df.sort_values(["Outcome bp", "Source"])


def gap_history(con: sqlite3.Connection, include_low: bool = False, cb: str = "fed") -> pd.DataFrame:
    sql = ("SELECT g.asof_date, g.meeting_id, g.venue, g.gap_bp, COALESCE(g.quality, 'ok') AS quality, "
           "g.quality_notes, m.decision_date FROM gaps g LEFT JOIN meetings m "
           "ON m.cb = g.cb AND m.meeting_id = g.meeting_id WHERE g.cb = ?")
    df = _df(con, sql, (cb,))
    if df.empty:
        return df
    if not include_low:
        df = df[df.quality != "low"]
    df["asof_date"] = pd.to_datetime(df["asof_date"])
    df["days_to_meeting"] = (pd.to_datetime(df["decision_date"]) - df["asof_date"]).dt.days
    df["venue_name"] = df["venue"].map(VENUE_NAMES).fillna(df["venue"])
    return df.sort_values(["meeting_id", "venue", "asof_date"])


def low_confidence(con: sqlite3.Connection, asof: str) -> pd.DataFrame:
    return _df(con, "SELECT meeting_id, venue, gap_bp, quality_notes FROM gaps "
                    "WHERE asof_date = ? AND quality = 'low' ORDER BY meeting_id, venue", (asof,))


def stale_inputs(con: sqlite3.Connection, asof: str) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT contract_or_tenor FROM rates_inputs WHERE asof_date = ? AND stale_flag = 1", (asof,))]


def volume_by_venue(con: sqlite3.Connection, asof: str) -> pd.DataFrame:
    """Total traded volume per venue and meeting from the latest quote snapshot on `asof`."""
    return _df(con, "SELECT meeting_id, venue, SUM(volume) AS volume FROM pm_quotes "
                    "WHERE substr(ts_utc, 1, 10) = ? GROUP BY meeting_id, venue", (asof,))
