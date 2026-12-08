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


# ---- analysis views ---------------------------------------------------------------------------

SOURCE_NAMES = {"rates": "Rates market", **SHORT_NAMES}


def premium_table(con: sqlite3.Connection, asof: str, cb: str = "fed", scale: float = 1.0,
                  table_bp: dict | None = None) -> pd.DataFrame:
    """Gap with and without an assumed risk premium in the rates-market expectation."""
    from rate_odds.derive.premium import adjust_path, share_explained
    rates = _df(con, "SELECT r.meeting_id, r.expected_delta_bp, m.effective_date, m.decision_date "
                     "FROM rates_implied r JOIN meetings m ON m.cb = r.cb AND m.meeting_id = r.meeting_id "
                     "WHERE r.asof_date = ? AND r.cb = ? ORDER BY m.decision_date", (asof, cb))
    if rates.empty:
        return rates
    table = {float(k): float(v) for k, v in (table_bp or {}).items()} or None
    adj = adjust_path(date.fromisoformat(asof),
                      [(r.meeting_id, date.fromisoformat(r.effective_date), r.expected_delta_bp) for r in rates.itertuples()],
                      table, scale)
    pm = _df(con, "SELECT DISTINCT venue, meeting_id, expected_delta_bp FROM pm_dist "
                  "WHERE asof_date = ? AND cb = ? AND venue IN ('kalshi', 'polymarket') AND expected_delta_bp IS NOT NULL",
             (asof, cb))
    out = []
    for a, d in zip(adj, rates.decision_date):
        row = {"Meeting": d, "Months ahead": round(a.horizon_months, 1),
               "Rates E[change] bp": a.rates_delta_bp, "Assumed premium bp": a.premium_bp,
               "Rates E[change] ex-premium bp": a.adjusted_delta_bp,
               "Extrapolated": "yes" if a.extrapolated else ""}
        for v in ("kalshi", "polymarket"):
            p = pm[(pm.venue == v) & (pm.meeting_id == a.meeting_id)]
            if len(p):
                e = float(p.iloc[0].expected_delta_bp)
                g = e - a.rates_delta_bp
                row[f"{SHORT_NAMES[v]} gap bp"] = g
                row[f"{SHORT_NAMES[v]} gap ex-premium bp"] = e - a.adjusted_delta_bp
                row[f"{SHORT_NAMES[v]} share explained"] = share_explained(g, a.premium_bp)
        out.append(row)
    return pd.DataFrame(out)


def friction_table(con: sqlite3.Connection, asof: str, cb: str = "fed", fee_rates: dict | None = None,
                   missing_side_cost: float = 0.05, open_bp: int = 50) -> pd.DataFrame:
    """Per meeting and venue: the band of expected change that spreads and fees alone allow."""
    from rate_odds.compare.frictions import friction_band, within_frictions
    from rate_odds.derive.buckets import Bucket
    fee_rates = fee_rates or {"kalshi": 0.07, "polymarket": 0.05}
    q = _df(con, "SELECT venue, meeting_id, market_id, delta_bp_low, delta_bp_high, yes_bid, yes_ask, last, ts_utc "
                 "FROM pm_quotes WHERE cb = ? AND substr(ts_utc, 1, 10) = ? AND venue IN ('kalshi', 'polymarket')",
             (cb, asof))
    if q.empty:
        return q
    q = q.sort_values("ts_utc").groupby(["venue", "market_id"], as_index=False).last()
    dist = _df(con, "SELECT DISTINCT venue, meeting_id, expected_delta_bp FROM pm_dist WHERE asof_date = ? AND cb = ?",
               (asof, cb))
    gaps = _df(con, "SELECT venue, meeting_id, gap_bp FROM gaps WHERE asof_date = ? AND cb = ?", (asof, cb))
    meetings = _df(con, "SELECT meeting_id, decision_date FROM meetings WHERE cb = ?", (cb,))
    out = []
    def num(x):
        return None if x is None or x != x else float(x)

    def whole(x):
        return None if num(x) is None else int(round(num(x)))

    for (venue, mid), g in q.groupby(["venue", "meeting_id"]):
        vals = [Bucket(whole(lo), whole(hi)).value(open_bp) for lo, hi in zip(g.delta_bp_low, g.delta_bp_high)]
        raw = [((num(b) + num(a)) / 2) if num(b) is not None and num(a) is not None else (num(la) or 0.0)
               for b, a, la in zip(g.yes_bid, g.yes_ask, g.last)]
        tot = sum(raw) or 1.0
        rows = [(v, r / tot, num(b), num(a), num(la)) for v, r, b, a, la in zip(vals, raw, g.yes_bid, g.yes_ask, g.last)]
        e = dist[(dist.venue == venue) & (dist.meeting_id == mid)]
        band = friction_band(rows, fee_rates.get(venue, 0.0), float(e.iloc[0].expected_delta_bp) if len(e) else None)
        gg = gaps[(gaps.venue == venue) & (gaps.meeting_id == mid)]
        gap = float(gg.iloc[0].gap_bp) if len(gg) else None
        w = within_frictions(gap, band.band_bp)
        dd = meetings.loc[meetings.meeting_id == mid, "decision_date"]
        out.append({"Meeting": dd.iloc[0] if len(dd) else mid, "Venue": SHORT_NAMES.get(venue, venue),
                    "Gap bp": gap, "Friction band +/- bp": band.band_bp,
                    "Avg cost per bucket (pp)": band.mean_cost_pp,
                    "Gap within frictions?": None if w is None else ("yes" if w else "no")})
    return pd.DataFrame(out).sort_values(["Meeting", "Venue"])


def accuracy_summary(con: sqlite3.Connection, cb: str = "fed") -> pd.DataFrame:
    df = _df(con, "SELECT source, horizon_days, COUNT(*) AS meetings, AVG(brier) AS brier, "
                  "AVG(log_score) AS log_score, AVG(prob_actual) AS prob_actual, AVG(error_bp) AS mean_error_bp, "
                  "AVG(ABS(error_bp)) AS mean_abs_error_bp FROM scores WHERE cb = ? "
                  "GROUP BY source, horizon_days ORDER BY horizon_days, source", (cb,))
    if len(df):
        df["source"] = df["source"].map(lambda s: SOURCE_NAMES.get(s, s))
    return df


def accuracy_detail(con: sqlite3.Connection, cb: str = "fed") -> pd.DataFrame:
    df = _df(con, "SELECT s.meeting_id, m.decision_date, s.source, s.horizon_days, s.asof_date, s.expected_delta_bp, "
                  "s.actual_delta_bp, s.prob_actual, s.brier FROM scores s LEFT JOIN meetings m "
                  "ON m.cb = s.cb AND m.meeting_id = s.meeting_id WHERE s.cb = ? "
                  "ORDER BY m.decision_date DESC, s.horizon_days, s.source", (cb,))
    if len(df):
        df["source"] = df["source"].map(lambda s: SOURCE_NAMES.get(s, s))
    return df


def outcomes(con: sqlite3.Connection, cb: str = "fed") -> pd.DataFrame:
    return _df(con, "SELECT m.decision_date, o.actual_delta_bp FROM outcomes o JOIN meetings m "
                    "ON m.cb = o.cb AND m.meeting_id = o.meeting_id WHERE o.cb = ? ORDER BY m.decision_date", (cb,))


def leadlag_table(con: sqlite3.Connection, cb: str = "fed", material_only: bool = True) -> pd.DataFrame:
    """One row per event and meeting: each source's move and hours-to-half, and who got there first."""
    from rate_odds.compare.leadlag import lead_hours
    df = _df(con, "SELECT event_id, event_type, event_ts_utc, meeting_id, source, move_bp, t_half_h, material "
                  "FROM event_response WHERE cb = ?", (cb,))
    if df.empty:
        return df
    out = []
    for (eid, mid), g in df.groupby(["event_id", "meeting_id"]):
        by = {r.source: r for r in g.itertuples()}
        if material_only and not any(r.material for r in by.values()):
            continue
        row = {"Event": eid, "Type": g.iloc[0].event_type.upper(), "Time (UTC)": g.iloc[0].event_ts_utc[:16],
               "Meeting": mid.split("-", 1)[1]}
        for s, r in by.items():
            row[f"{SOURCE_NAMES.get(s, s)} move bp"] = r.move_bp
            row[f"{SOURCE_NAMES.get(s, s)} hours to half"] = r.t_half_h
        th = {s: r.t_half_h if r.material else None for s, r in by.items()}
        for pm in ("kalshi", "polymarket"):
            if "rates" in th and pm in th:
                row[f"Rates lead vs {SHORT_NAMES[pm]} (h)"] = lead_hours(th["rates"], th[pm])
        if "kalshi" in th and "polymarket" in th:
            row["Polymarket lead vs Kalshi (h)"] = lead_hours(th["polymarket"], th["kalshi"])
        out.append(row)
    return pd.DataFrame(out).sort_values("Time (UTC)", ascending=False) if out else pd.DataFrame()


def leadlag_counts(table: pd.DataFrame) -> pd.DataFrame:
    """How often each side got halfway first (ties within the hour counted separately)."""
    rows = []
    for col in [c for c in table.columns if " lead vs " in c]:
        x = table[col].dropna()
        if len(x):
            a, b = col.replace(" (h)", "").split(" lead vs ")
            rows.append({"Comparison": f"{a} vs {b}", "Events": len(x), "First to move": f"{a} {int((x > 0).sum())}, "
                         f"{b} {int((x < 0).sum())}, same hour {int((x == 0).sum())}",
                         "Median hours the first-named is ahead": float(x.median())})
    return pd.DataFrame(rows)


def event_path(con: sqlite3.Connection, event_id: str, meeting_id: str) -> pd.DataFrame:
    df = _df(con, "SELECT source, ts_utc, expected_delta_bp FROM event_paths WHERE event_id = ? AND meeting_id = ? "
                  "ORDER BY ts_utc", (event_id, meeting_id))
    if len(df):
        df["Source"] = df["source"].map(lambda s: SOURCE_NAMES.get(s, s))
        df["ts_utc"] = pd.to_datetime(df["ts_utc"])
    return df
