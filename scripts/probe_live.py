"""Live probe (Phase 1 step 1). Run on your own machine:
    python scripts/probe_live.py
Prints what each source returns today and saves raw responses to data/raw/<today>/probe_*.json
(git-ignored). Compare against CLAUDE.md section 10; update parsers if fields changed."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rate_odds.calendars import load_meetings, meeting_by_date  # noqa: E402
from rate_odds.config import repo_path, sources  # noqa: E402
from rate_odds.fetch import kalshi as kx  # noqa: E402
from rate_odds.fetch import polymarket as pmk  # noqa: E402
from rate_odds.fetch.http import HttpClient, dump_json  # noqa: E402
from rate_odds.fetch.nyfed import NyFedClient, parse_effr  # noqa: E402


def main() -> None:
    cfg = sources()
    today = date.today()
    raw = repo_path(cfg["paths"]["raw_dir"])
    h = cfg["http"]
    http = HttpClient(4, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])
    meetings = load_meetings("fed")

    kc = kx.KalshiClient(http, cfg["kalshi"]["base_url"])
    for series in cfg["kalshi"]["series"].values():
        evs = kc.events(series)
        dump_json(raw, today, f"probe_kalshi_{series}", evs)
        print(f"\nKalshi {series}: {len(evs)} open events")
        for e in evs:
            d = kx.event_decision_date(e)
            m = meeting_by_date(meetings, d)
            tag = "OK" if m and m.has_decision else ("NO DECISION" if m else "NOT IN CALENDAR")
            print(f"  {e['event_ticker']:<24} {d}  {len(e.get('markets', []))} markets  [{tag}]")
        if evs and evs[0].get("markets"):
            print("  market fields:", ", ".join(sorted(evs[0]["markets"][0].keys())))

    pc = pmk.PolymarketClient(http, cfg["polymarket"]["gamma_url"], cfg["polymarket"]["clob_url"])
    evs = pc.search_events(cfg["polymarket"]["fed_search_query"])
    dump_json(raw, today, "probe_polymarket_search", evs)
    print(f"\nPolymarket search: {len(evs)} events")
    for e in evs:
        ym = pmk.event_meeting_month(e, cfg["polymarket"]["fed_meeting_regex"])
        print(f"  {e.get('title')!r:<50} slug={e.get('slug')}  meeting_month={ym}")
        for mk in e.get("markets", [])[:6]:
            yes, _ = pmk.token_ids(mk)
            print(f"     {mk.get('groupItemTitle')!r:<22} bid={mk.get('bestBid')} ask={mk.get('bestAsk')} yes_token={str(yes)[:16]}...")

    ny = NyFedClient(http, cfg["rates"]["nyfed"]["latest_url"], cfg["rates"]["nyfed"]["effr_search_url"])
    latest = ny.latest()
    dump_json(raw, today, "probe_nyfed_latest", latest)
    print("\nNY Fed EFFR:", parse_effr(latest))


if __name__ == "__main__":
    main()
