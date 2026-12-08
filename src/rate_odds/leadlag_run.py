"""Lead/lag after news: `python -m rate_odds leadlag --days 30`.

For each event in config/events.yaml (CPI releases, plus FOMC and MPC decisions from
meetings.yaml) and each of the next few meetings, rebuild an hourly path of the expected rate
change from each source, then record how far each moved across the event and how many hours
each took to get halfway (compare/leadlag.py).

Hourly is the finest free history: Kalshi candlesticks (60 min), Polymarket prices-history
(fidelity 60), Yahoo 60-minute ZQ bars (about the last 730 days, and only for contracts Yahoo
still lists). The BoE has no free intraday rates series, so BoE events compare Kalshi with
Polymarket only. Data stays in data/ (never committed).
"""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from rate_odds.calendars import Meeting, load_meetings
from rate_odds.compare.leadlag import event_response
from rate_odds.derive.buckets import BucketParseError, Bucket, kalshi_decision_bucket, polymarket_label_bucket
from rate_odds.derive.fedwatch import fedwatch_path, implied_avg_rate
from rate_odds.derive.pm_distribution import Quote, build_distribution

log = logging.getLogger(__name__)
HOUR = 3600


@dataclass(frozen=True)
class Event:
    event_id: str
    event_type: str      # cpi | fomc | mpc | other
    cb: str
    ts: int              # unix seconds, UTC
    name: str


def _ts(d: date, hhmm: str, tz: str) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    return int(datetime.combine(d, time(h, m), ZoneInfo(tz)).timestamp())


def build_events(events_cfg: dict, fed: list[Meeting], boe: list[Meeting]) -> list[Event]:
    out: list[Event] = []
    cpi = events_cfg.get("cpi") or {}
    for d in cpi.get("dates", []):
        dd = date.fromisoformat(d)
        out.append(Event(f"CPI-{d}", "cpi", "fed", _ts(dd, cpi.get("time", "08:30"), cpi.get("tz", "America/New_York")),
                         f"US CPI {d}"))
    for m in fed:
        if m.has_decision:
            out.append(Event(f"FOMC-{m.decision_date}", "fomc", "fed",
                             _ts(m.decision_date, "14:00", "America/New_York"), f"FOMC decision {m.decision_date}"))
    for m in boe:
        if m.has_decision:
            out.append(Event(f"MPC-{m.decision_date}", "mpc", "boe",
                             _ts(m.decision_date, "12:00", "Europe/London"), f"MPC decision {m.decision_date}"))
    for o in events_cfg.get("other") or []:
        d, hhmm = o["datetime"].split(" ")
        out.append(Event(f"OTHER-{d}-{o['name'][:30].replace(' ', '_')}", "other", o.get("cb", "fed"),
                         _ts(date.fromisoformat(d), hhmm, o.get("tz", "America/New_York")), o["name"]))
    return sorted(out, key=lambda e: e.ts)


def meetings_after(ev: Event, meetings: list[Meeting], n: int) -> list[Meeting]:
    """Next n decision meetings whose decision comes after the event (an FOMC event's own
    meeting is excluded: its outcome is known the moment the event happens)."""
    ev_day = datetime.fromtimestamp(ev.ts, tz=timezone.utc).date()
    return [m for m in meetings if m.has_decision and m.decision_date > ev_day][:n]


def hour_grid(t0: int, pre_hours: int, post_hours: int) -> list[int]:
    start = (t0 // HOUR) * HOUR - pre_hours * HOUR
    return list(range(start, t0 + post_hours * HOUR + 1, HOUR))


def _asof(series: list[tuple[int, object]], t: int):
    i = bisect_right([s[0] for s in series], t)
    return series[i - 1][1] if i else None


# ---- pure path builders --------------------------------------------------------------------

def futures_paths(grid: list[int], zq_bars: dict[tuple[int, int], list[tuple[int, float]]],
                  effr: list[tuple[date, float]], all_meetings: list[Meeting], wanted: list[Meeting],
                  late_month_min_days: int = 8) -> dict[str, list[tuple[int, float]]]:
    """Hourly FedWatch expected change for each wanted meeting.

    zq_bars: (y, m) -> [(bar END unix ts, close)], sorted. effr: (date, EFFR) sorted; the EFFR
    used at hour t is the last one published for a day before t's date.
    """
    out: dict[str, list[tuple[int, float]]] = {m.meeting_id: [] for m in wanted}
    eff = {m.decision_date: m.effective_date for m in all_meetings if m.has_decision}
    for t in grid:
        d = datetime.fromtimestamp(t, tz=timezone.utc).date()
        r0 = [v for dd, v in effr if dd < d]
        if not r0:
            continue
        month_avg = {}
        y, mo = d.year, d.month
        while (y, mo) in zq_bars:
            px = _asof(zq_bars[(y, mo)], t)
            if px is None:
                break
            month_avg[(y, mo)] = implied_avg_rate(px)
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        if not month_avg:
            continue
        fw = fedwatch_path(d, r0[-1], month_avg, eff, late_month_min_days)
        by_dec = {x.decision_date: x.expected_delta_bp for x in fw.meetings}
        for m in wanted:
            if m.decision_date in by_dec:
                out[m.meeting_id].append((t, by_dec[m.decision_date]))
    return out


def pm_path(grid: list[int], markets: list[tuple[Bucket, list[tuple[int, tuple]]]],
            open_bp: int = 50, max_spread: float = 0.10) -> list[tuple[int, float]]:
    """markets: (bucket, [(ts, (bid, ask, last))]) sorted by ts. Each hour uses every market's
    latest observation at or before that hour; hours where nothing has traded yet are skipped."""
    out = []
    for t in grid:
        quotes = []
        for b, series in markets:
            q = _asof(series, t)
            if q is not None:
                quotes.append(Quote("", b, *q))
        if len(quotes) < max(2, len(markets) // 2):
            continue
        try:
            out.append((t, build_distribution(quotes, open_bp, max_spread).expected_delta_bp))
        except ValueError:
            continue
    return out


# ---- network side ------------------------------------------------------------------------

def _yahoo_intraday(ticker: str, start: int, end: int, interval: str) -> list[tuple[int, float]]:
    import yfinance as yf
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    df = yf.Ticker(ticker).history(start=datetime.fromtimestamp(start - 2 * HOUR, tz=timezone.utc),
                                   end=datetime.fromtimestamp(end + HOUR, tz=timezone.utc),
                                   interval=interval, auto_adjust=False)
    if df is None or df.empty:
        return []
    step = 3600 if interval == "60m" else int(interval.rstrip("m")) * 60
    # Yahoo stamps a bar at its START; shift to the end so "at or before t" never peeks ahead.
    return sorted((int(idx.timestamp()) + step, float(r["Close"])) for idx, r in df.iterrows())


def run_leadlag(days: int = 30, today: date | None = None) -> int:
    from rate_odds.config import load_yaml, repo_path, sources
    from rate_odds.derive.fedwatch import zq_ticker
    from rate_odds.fetch import kalshi as kx
    from rate_odds.fetch import polymarket as pmk
    from rate_odds.fetch.http import HttpClient
    from rate_odds.fetch.nyfed import NyFedClient, parse_effr
    from rate_odds.pipeline_boe import polymarket_boe_meeting
    from rate_odds.store.db import connect, upsert

    cfg = sources()
    lc = cfg.get("leadlag", {})
    pre_h, post_h = int(lc.get("pre_hours", 6)), int(lc.get("post_hours", 24))
    n_meet = int(lc.get("meetings_after_event", 2))
    min_move = float(lc.get("min_move_bp", 2.0))
    open_bp = int(cfg.get("method", {}).get("open_bucket_bp", 50))
    today = today or date.today()
    now = int(datetime.now(timezone.utc).timestamp())

    fed, boe = load_meetings("fed"), load_meetings("boe")
    events = [e for e in build_events(load_yaml("events.yaml"), fed, boe)
              if e.ts + post_h * HOUR <= now and e.ts >= now - days * 86400]
    if not events:
        log.info("no events in the last %d days with %dh of data after them", days, post_h)
        return 0

    h = cfg["http"]
    def client(rate: float) -> HttpClient:
        return HttpClient(rate, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])
    k, p = cfg["kalshi"], cfg["polymarket"]
    kc = kx.KalshiClient(client(k["max_requests_per_s"]), k["base_url"])
    pc = pmk.PolymarketClient(client(p["max_requests_per_s"]), p["gamma_url"], p["clob_url"])
    ny = cfg["rates"]["nyfed"]
    effr_obs = parse_effr(NyFedClient(client(5), ny["latest_url"], ny["effr_search_url"])
                          .effr_history(today - timedelta(days=days + 10), today))
    effr = [(o.date, o.effr) for o in effr_obs]

    kalshi_events: dict[str, list[dict]] = {}
    for cb, key in (("fed", "fed_decision"), ("boe", "boe_decision")):
        series = k["series"].get(key)
        if series:
            evs = []
            for status in ("open", "closed", "settled"):
                try:
                    evs += kc.events(series, status=status)
                except Exception as e:  # noqa: BLE001
                    log.info("kalshi %s %s events: %s", series, status, e)
            kalshi_events[cb] = evs
    poly_fed = [e for e in pc.search_events(p["fed_search_query"], active_only=False)
                if re.match(p["fed_event_title_regex"], e.get("title", ""), re.I)]
    poly_boe = pc.search_events(cfg["boe"].get("polymarket_search_query", "bank of england decision"), active_only=False)

    def kalshi_markets(cb: str, m: Meeting, start: int, end: int):
        series = k["series"]["fed_decision" if cb == "fed" else "boe_decision"]
        evs = [e for e in kalshi_events.get(cb, []) if kx.event_decision_date(e) == m.decision_date]
        out = []
        for e in evs[:1]:
            for mk in e.get("markets", []):
                try:
                    b = kalshi_decision_bucket(mk.get("custom_strike"), mk.get("rules_primary"))
                except BucketParseError:
                    continue
                period = int(lc.get("kalshi_period_minutes", 60))
                try:
                    cs = kc.candlesticks(series, mk["ticker"], start, end, period)
                except Exception:  # noqa: BLE001 - older markets live under /historical
                    cs = kc.historical_candlesticks(mk["ticker"], start, end, period)
                pts = []
                for c in cs:
                    cp = kx.candle_prices(c)
                    pts.append((cp["end_ts"], (cp["yes_bid"], cp["yes_ask"], cp["last"])))
                out.append((b, sorted(pts)))
        return out

    def poly_markets(cb: str, m: Meeting, start: int, end: int):
        if cb == "fed":
            evs = [e for e in poly_fed if pmk.event_meeting_month(e, p["fed_meeting_regex"]) ==
                   (m.decision_date.year, m.decision_date.month)]
        else:
            evs = [e for e in poly_boe if polymarket_boe_meeting(e, boe, cfg["boe"]["polymarket_title_regex"]) == m]
        out = []
        for e in evs[:1]:
            for mk in e.get("markets", []):
                try:
                    b = polymarket_label_bucket(mk.get("groupItemTitle", ""))
                except BucketParseError:
                    continue
                yes, _ = pmk.token_ids(mk)
                if not yes:
                    continue
                hist = pc.prices_history(yes, start, end, int(lc.get("polymarket_fidelity_minutes", 60)))
                out.append((b, sorted((int(x["t"]), (None, None, float(x["p"]))) for x in hist)))
        return out

    con = connect(repo_path(cfg["paths"]["db_path"]))
    n = 0
    for ev in events:
        grid = hour_grid(ev.ts, pre_h, post_h)
        meetings = fed if ev.cb == "fed" else boe
        wanted = meetings_after(ev, meetings, n_meet)
        if not wanted:
            continue
        paths: dict[tuple[str, str], list[tuple[int, float]]] = {}
        if ev.cb == "fed":
            zq: dict[tuple[int, int], list[tuple[int, float]]] = {}
            d0 = datetime.fromtimestamp(grid[0], tz=timezone.utc).date()
            y, mo = d0.year, d0.month
            last = wanted[-1].effective_date
            end_ym = (last.year + 1, 1) if last.month == 12 else (last.year, last.month + 1)
            while (y, mo) <= end_ym:
                bars = _yahoo_intraday(zq_ticker(y, mo, cfg["rates"]["zq"]["ticker_template"]), grid[0], grid[-1],
                                       lc.get("yahoo_interval", "60m"))
                if not bars:
                    log.info("%s: Yahoo has no intraday bars for %s; futures path stops there", ev.event_id, zq_ticker(y, mo))
                    break
                zq[(y, mo)] = bars
                y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
            for mid, pts in futures_paths(grid, zq, effr, meetings, wanted,
                                          int(cfg["method"].get("late_month_min_days", 8))).items():
                paths[("rates", mid)] = pts
        for m in wanted:
            for venue, fn in (("kalshi", kalshi_markets), ("polymarket", poly_markets)):
                try:
                    mk = fn(ev.cb, m, grid[0] - 2 * HOUR, grid[-1])
                except Exception as e:  # noqa: BLE001 - one venue failing should not stop the rest
                    log.warning("%s %s %s: %s", ev.event_id, venue, m.meeting_id, e)
                    continue
                if mk:
                    paths[(venue, m.meeting_id)] = pm_path(grid, mk, open_bp,
                                                           float(cfg["method"].get("max_spread_for_mid", 0.10)))
        resp_rows, path_rows = [], []
        for (src, mid), pts in paths.items():
            if not pts:
                continue
            r = event_response(pts, ev.ts, post_h, min_move)
            resp_rows.append({"event_id": ev.event_id, "event_type": ev.event_type,
                              "event_ts_utc": datetime.fromtimestamp(ev.ts, tz=timezone.utc).isoformat(),
                              "cb": ev.cb, "meeting_id": mid, "source": src, "pre_bp": r.pre_bp, "post_bp": r.post_bp,
                              "move_bp": r.move_bp, "t_half_h": r.t_half_h, "n_points": r.n_points,
                              "material": int(r.material)})
            path_rows += [{"event_id": ev.event_id, "meeting_id": mid, "source": src,
                           "ts_utc": datetime.fromtimestamp(t, tz=timezone.utc).isoformat(), "expected_delta_bp": v}
                          for t, v in pts]
        upsert(con, "event_response", resp_rows)
        upsert(con, "event_paths", path_rows)
        n += len(resp_rows)
        log.info("%s: %d source/meeting path(s)", ev.event_id, len(resp_rows))
    con.close()
    return n
