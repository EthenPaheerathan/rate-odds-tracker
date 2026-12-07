"""Backfill daily history: Kalshi daily candles, Polymarket prices-history (chunked),
whatever ZQ history yfinance returns (stale rows flagged), NY Fed EFFR history.

Each historical day is rebuilt into an `Inputs` and passed through the same `compute()` as the
daily run, so history and live rows are produced by identical code.

Alignment: daily candles / last-point-of-day are used. Sampling PM prices at the futures
settlement time from hourly history (CLAUDE.md 3d) is a TODO.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from rate_odds.calendars import load_meetings
from rate_odds.config import repo_path, sources
from rate_odds.derive.fedwatch import zq_months, zq_ticker
from rate_odds.fetch import kalshi as kx
from rate_odds.fetch import polymarket as pmk
from rate_odds.fetch.http import HttpClient, dump_json
from rate_odds.fetch.nyfed import NyFedClient, parse_effr
from rate_odds.fetch.zq_futures import fetch_history
from rate_odds.pipeline import Inputs, compute
from rate_odds.store.db import connect, upsert

log = logging.getLogger(__name__)


def _ts(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def _utc_day(ts: int) -> date:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date()


def kalshi_daily_events(kc: kx.KalshiClient, series: str, events: list[dict], start: date, end: date) -> dict[date, list[dict]]:
    """Rebuild per-day event dicts with markets priced from daily candle closes."""
    per_day: dict[date, dict[str, dict]] = defaultdict(dict)
    for ev in events:
        for mk in ev.get("markets", []):
            try:
                candles = kc.candlesticks(series, mk["ticker"], _ts(start), _ts(end + timedelta(days=1)), 1440)
            except Exception as e:  # noqa: BLE001 - one bad market should not stop the backfill
                log.warning("candles %s: %s", mk["ticker"], e)
                continue
            for c in candles:
                cp = kx.candle_prices(c)
                d = _utc_day(cp["end_ts"] - 1)
                e2 = per_day[d].setdefault(ev["event_ticker"], {**{k: v for k, v in ev.items() if k != "markets"}, "markets": []})
                e2["markets"].append({
                    **{k: mk.get(k) for k in ("ticker", "custom_strike", "rules_primary", "yes_sub_title", "floor_strike", "strike_type")},
                    "yes_bid_dollars": cp["yes_bid"], "yes_ask_dollars": cp["yes_ask"],
                    "last_price_dollars": cp["last"], "volume_fp": cp["volume"], "open_interest_fp": cp["open_interest"]})
    return {d: list(evs.values()) for d, evs in per_day.items()}


def polymarket_daily_events(pc: pmk.PolymarketClient, events: list[dict], start: date, end: date, chunk_days: int) -> dict[date, list[dict]]:
    """Per-day copies of the Fed events with each outcome priced at its last history point that day
    (history has no bid/ask, so these enter as last-trade prices and are flagged)."""
    series: dict[str, dict[date, float]] = {}
    for ev in events:
        for mk in ev.get("markets", []):
            yes, _ = pmk.token_ids(mk)
            if not yes:
                continue
            pts = pc.prices_history_chunked(yes, _ts(start), _ts(end + timedelta(days=1)), chunk_days)
            by_day: dict[date, float] = {}
            for pt in pts:
                by_day[_utc_day(pt["t"])] = pt["p"]
            series[mk.get("conditionId") or mk.get("id")] = by_day
    days = sorted({d for s in series.values() for d in s})
    out: dict[date, list[dict]] = {}
    for d in days:
        evs = []
        for ev in events:
            mks = []
            for mk in ev.get("markets", []):
                p = series.get(mk.get("conditionId") or mk.get("id"), {}).get(d)
                if p is None:
                    continue
                mks.append({**{k: mk.get(k) for k in ("groupItemTitle", "conditionId", "id", "slug")},
                            "bestBid": None, "bestAsk": None, "lastTradePrice": p, "closed": False})
            if mks:
                evs.append({**{k: v for k, v in ev.items() if k != "markets"}, "markets": mks})
        out[d] = evs
    return out


def run_backfill(start: date, end: date | None = None) -> int:
    cfg = sources()
    end = end or date.today()
    h = cfg["http"]
    def client(rate: float) -> HttpClient:
        return HttpClient(rate, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])

    raw_base = repo_path(cfg["paths"]["raw_dir"])
    meetings = load_meetings("fed")

    ny = cfg["rates"]["nyfed"]
    nyc = NyFedClient(client(5), ny["latest_url"], ny["effr_search_url"])
    hist = nyc.effr_history(start - timedelta(days=45), end)
    dump_json(raw_base, end, "backfill_nyfed_effr", hist)
    effr = parse_effr(hist)

    zq_hist: dict[tuple[int, int], dict[date, tuple[float, bool]]] = {}
    span = (end.year - start.year) * 12 + end.month - start.month
    months = zq_months(start, span + cfg["rates"]["zq"]["months_forward"])
    for ym in months:
        bars = fetch_history(zq_ticker(*ym, cfg["rates"]["zq"]["ticker_template"]), period="max")
        zq_hist[ym] = {b.date: (b.close, b.stale) for b in bars}
    log.info("ZQ coverage: %s", {zq_ticker(*k): len(v) for k, v in zq_hist.items()})

    k = cfg["kalshi"]
    kc = kx.KalshiClient(client(k["max_requests_per_s"]), k["base_url"])
    kd_events = kc.events(k["series"]["fed_decision"])
    kl_events = kc.events(k["series"]["fed_ladder"])
    kd = kalshi_daily_events(kc, k["series"]["fed_decision"], kd_events, start, end)
    kl = kalshi_daily_events(kc, k["series"]["fed_ladder"], kl_events, start, end)

    p = cfg["polymarket"]
    pc = pmk.PolymarketClient(client(p["max_requests_per_s"]), p["gamma_url"], p["clob_url"])
    title_re = re.compile(p["fed_event_title_regex"])
    poly_events = [e for e in pc.search_events(p["fed_search_query"]) if title_re.match(e.get("title", ""))]
    pd_ = polymarket_daily_events(pc, poly_events, start, end, p["history_chunk_days"])

    con = connect(repo_path(cfg["paths"]["db_path"]))
    n_days = 0
    d = start
    while d <= end:
        effr_upto = [o for o in effr if o.date <= d]
        zq_day = {}
        for ym in zq_months(d, 18):
            closes = {dd: v for dd, v in zq_hist.get(ym, {}).items() if dd <= d}
            if not closes:
                break
            last_day = max(closes)
            if (d - last_day).days > 4:  # no recent close for this contract
                break
            zq_day[ym] = closes[last_day]
        if effr_upto and zq_day:
            inp = Inputs(d, meetings, effr_upto, zq_day, kd.get(d, []), kl.get(d, []), pd_.get(d, []))
            out = compute(inp, cfg)
            for table, rs in out.rows.items():
                if table != "pm_quotes":  # quotes table is for live snapshots only
                    upsert(con, table, rs)
            n_days += 1
        d += timedelta(days=1)
    con.close()
    log.info("backfilled %d day(s)", n_days)
    return n_days
