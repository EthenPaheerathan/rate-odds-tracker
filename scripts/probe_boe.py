"""Live probe for Phase 2 (Bank of England). Run on your own machine:
    python scripts\\probe_boe.py
Prints the OIS workbook layout, the IADB response, whether the parsers accept them, the empirical
Bank Rate effective-date lag, and any BoE markets on Polymarket and Kalshi. Raw files go to
data/raw/<today>/ (git-ignored). Paste the output back to Claude if anything says FAILED."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rate_odds.calendars import load_meetings  # noqa: E402
from rate_odds.config import repo_path, sources  # noqa: E402
from rate_odds.fetch import polymarket as pmk  # noqa: E402
from rate_odds.fetch.boe_curve import describe_zip, fetch_zip, parse_zip  # noqa: E402
from rate_odds.fetch.boe_iadb import bank_rate_changes, fetch_iadb, infer_effective_lag, parse_iadb_csv  # noqa: E402
from rate_odds.fetch.http import HttpClient, dump_json, raw_dir  # noqa: E402


def main() -> None:
    cfg = sources()
    b = cfg["boe"]
    today = date.today()
    out_dir = raw_dir(repo_path(cfg["paths"]["raw_dir"]), today)
    h = cfg["http"]
    http = HttpClient(2, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])
    http.session.headers["Accept"] = "*/*"

    print("== BoE OIS zip")
    content = fetch_zip(http, b["ois_latest_zip"])
    (out_dir / "probe_boe_ois_latest.zip").write_bytes(content)
    print(describe_zip(content))
    try:
        curves = parse_zip(content)
        c = curves[-1]
        print(f"\nPARSED OK: {len(curves)} dated curves from {c.source}; latest {c.curve_date}, "
              f"maturities {c.maturities_months[:4]}...{c.maturities_months[-1]} months, rates {c.rates_pct[:4]}...")
    except Exception as e:  # noqa: BLE001
        print(f"\nPARSE FAILED: {e}")

    print("\n== IADB Bank Rate + SONIA")
    text = fetch_iadb(http, b["iadb_csv"], today - timedelta(days=400))
    (out_dir / "probe_boe_iadb.csv").write_text(text, encoding="utf-8")
    print(text[:300])
    try:
        obs = parse_iadb_csv(text)
        print(f"PARSED OK: {len(obs)} rows, last {obs[-1]}")
        print("Bank Rate changes:", bank_rate_changes(obs))
        lags = infer_effective_lag(obs, [m.decision_date for m in load_meetings("boe")] +
                                   [date(2026, 11, 5), date(2026, 9, 17), date(2026, 8, 6)])
        print("Effective lag (days after decision) seen in IADB:", lags or "no changes near listed decisions")
    except Exception as e:  # noqa: BLE001
        print(f"PARSE FAILED: {e}")

    print("\n== Polymarket BoE events")
    pc = pmk.PolymarketClient(http, cfg["polymarket"]["gamma_url"], cfg["polymarket"]["clob_url"])
    evs = pc.search_events(b["polymarket_search_query"])
    dump_json(repo_path(cfg["paths"]["raw_dir"]), today, "probe_polymarket_boe", evs)
    for e in evs:
        print(f"  {e.get('title')!r} end={e.get('endDate')} slug={e.get('slug')}")
        for mk in e.get("markets", [])[:6]:
            print(f"     {mk.get('groupItemTitle')!r} bid={mk.get('bestBid')} ask={mk.get('bestAsk')}")

    print("\n== Kalshi series search (BoE / UK)")
    k = cfg["kalshi"]
    try:
        series = http.get_json(f"{k['base_url']}/series", {"category": "Economics"}).get("series", [])
        hits = [s for s in series if any(w in (s.get("title", "") + s.get("ticker", "")).lower()
                                         for w in ("england", "boe", "uk rate", "bank rate"))]
        print("  matches:", [(s.get("ticker"), s.get("title")) for s in hits] or "none")
    except Exception as e:  # noqa: BLE001
        print(f"  series search failed: {e}")


if __name__ == "__main__":
    main()
