"""Accuracy after each decision: `python -m rate_odds score`.

1. Reads the actual decision from official series (NY Fed target range, BoE Bank Rate) and
   stores it in `outcomes`.
2. For every decided meeting, source (rates market, Kalshi, Polymarket) and horizon (1/7/30/60
   days before), takes the stored snapshot from that day and scores it: probability put on what
   happened, Brier score, log score, and the error of the expected change.

Scores need snapshots from before the decision, so they come from the daily run and the backfill.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, timedelta

from rate_odds.calendars import load_meetings
from rate_odds.compare.outcomes import outcomes_from_series
from rate_odds.compare.scoring import pick_snapshot, score

log = logging.getLogger(__name__)

RATES_SOURCE = {"fed": "fedwatch_zq", "boe": "boe_ois"}


def outcome_rows(cb: str, actual: dict[str, float], source_url: str) -> list[dict]:
    return [{"cb": cb, "meeting_id": mid, "actual_delta_bp": bp, "source_url": source_url}
            for mid, bp in sorted(actual.items())]


def compute_scores(con: sqlite3.Connection, cb: str, horizons: tuple[int, ...] = (1, 7, 30, 60),
                   tolerance_days: int = 3) -> list[dict]:
    """Score every stored snapshot of every decided meeting. Reads only; returns rows for `scores`."""
    rows: list[dict] = []
    decided = con.execute(
        "SELECT o.meeting_id, o.actual_delta_bp, m.decision_date FROM outcomes o "
        "JOIN meetings m ON m.cb = o.cb AND m.meeting_id = o.meeting_id WHERE o.cb = ?", (cb,)).fetchall()
    for mid, actual, decision in decided:
        # source -> asof -> (probs, expected)
        snaps: dict[str, dict[str, tuple[dict[float, float], float]]] = {}
        for asof, pj, e in con.execute(
                "SELECT asof_date, p_buckets_json, expected_delta_bp FROM rates_implied "
                "WHERE cb = ? AND meeting_id = ?", (cb, mid)):
            probs = {float(k): v for k, v in json.loads(pj)["per_meeting"].items()}
            snaps.setdefault("rates", {})[asof] = (probs, e)
        for venue, asof, bp, p, e in con.execute(
                "SELECT venue, asof_date, bucket_bp, prob_norm, expected_delta_bp FROM pm_dist "
                "WHERE cb = ? AND meeting_id = ?", (cb, mid)):
            probs, _ = snaps.setdefault(venue, {}).setdefault(asof, ({}, e))
            probs[float(bp)] = probs.get(float(bp), 0.0) + (p or 0.0)
        for source, by_asof in snaps.items():
            for h in horizons:
                a = pick_snapshot(list(by_asof), decision, h, tolerance_days)
                if a is None or a >= decision:
                    continue
                probs, e = by_asof[a]
                if not probs:
                    continue
                s = score(probs, actual, e)
                rows.append({"cb": cb, "meeting_id": mid, "source": source, "horizon_days": h, "asof_date": a,
                             "expected_delta_bp": round(s.expected_delta_bp, 4), "actual_delta_bp": actual,
                             "error_bp": round(s.error_bp, 4), "prob_actual": round(s.prob_actual, 6),
                             "brier": round(s.brier, 6), "log_score": round(s.log_score, 6)})
    return rows


def _policy_series(cb: str, cfg: dict, start: date, end: date) -> tuple[list[tuple[date, float]], str]:
    from rate_odds.fetch.http import HttpClient
    h = cfg["http"]
    http = HttpClient(2, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])
    if cb == "fed":
        from rate_odds.fetch.nyfed import NyFedClient, parse_effr
        ny = cfg["rates"]["nyfed"]
        obs = parse_effr(NyFedClient(http, ny["latest_url"], ny["effr_search_url"]).effr_history(start, end))
        return [(o.date, o.target_high) for o in obs], "https://markets.newyorkfed.org (EFFR target range)"
    from rate_odds.fetch.boe_iadb import fetch_iadb, parse_iadb_csv
    http.session.headers["Accept"] = "text/csv,*/*"
    obs = parse_iadb_csv(fetch_iadb(http, cfg["boe"]["iadb_csv"], start))
    return [(o.date, o.bank_rate) for o in obs if o.bank_rate is not None], "https://www.bankofengland.co.uk (IADB IUDBEDR)"


def run_score(cbs: tuple[str, ...] = ("fed", "boe"), today: date | None = None) -> dict[str, int]:
    from rate_odds.config import repo_path, sources
    from rate_odds.store.db import connect, upsert

    cfg = sources()
    sc = cfg.get("scoring", {})
    horizons = tuple(sc.get("horizons_days", (1, 7, 30, 60)))
    tol = int(sc.get("snapshot_tolerance_days", 3))
    today = today or date.today()
    con = connect(repo_path(cfg["paths"]["db_path"]))
    counts = {}
    for cb in cbs:
        meetings = load_meetings(cb)
        decided = [m for m in meetings if m.has_decision and m.effective_date <= today]
        if not decided:
            continue
        try:
            series, url = _policy_series(cb, cfg, decided[0].decision_date - timedelta(days=10), today)
        except Exception:  # noqa: BLE001 - one central bank failing should not stop the other
            log.exception("%s: could not fetch the policy-rate series", cb)
            continue
        actual = outcomes_from_series(series, meetings, today)
        upsert(con, "meetings", [{"cb": cb, "meeting_id": m.meeting_id, "decision_date": m.decision_date.isoformat(),
                                  "effective_date": m.effective_date.isoformat(), "status": m.status,
                                  "source_url": m.source_url, "retrieved_on": m.retrieved_on} for m in meetings])
        upsert(con, "outcomes", outcome_rows(cb, actual, url))
        rows = compute_scores(con, cb, horizons, tol)
        upsert(con, "scores", rows)
        counts[cb] = len(rows)
        log.info("%s: %d decided meeting(s), %d score row(s)", cb, len(actual), len(rows))
    con.close()
    return counts


def summary_scores(con: sqlite3.Connection) -> str:
    rows = con.execute("SELECT cb, source, horizon_days, COUNT(*), AVG(brier), AVG(prob_actual), AVG(error_bp) "
                       "FROM scores GROUP BY cb, source, horizon_days ORDER BY cb, horizon_days, source").fetchall()
    if not rows:
        return "No scores yet: they need snapshots from before a decision (daily runs or backfill)."
    out = ["cb   source        days  n  Brier  P(actual)  mean error bp"]
    for cb, src, h, n, b, p, e in rows:
        out.append(f"{cb:4} {src:13} {h:4} {n:3}  {b:.3f}  {p:8.0%}  {e:+8.1f}")
    return "\n".join(out)
