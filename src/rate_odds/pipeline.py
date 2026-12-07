"""Daily Fed pipeline: fetch -> raw dump -> derive -> compare -> upsert.

`compute()` is pure (inputs in, table rows out) so it can be tested on fixtures;
`run()` does the network calls on the user's own machine.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from rate_odds.calendars import Meeting, load_meetings, meeting_by_date, meeting_by_month, upcoming_decisions
from rate_odds.compare.gap import cross_venue_bp, gap_bp, gap_pp
from rate_odds.compare.quality import QualityInputs, assess
from rate_odds.derive.buckets import BucketParseError, kalshi_decision_bucket, polymarket_label_bucket
from rate_odds.derive.fedwatch import (
    cumulative_distributions, effr_lower_bound_spread, fedwatch_path, implied_avg_rate,
    target_upper_path, two_bucket, zq_months, zq_ticker,
)
from rate_odds.derive.pm_distribution import Quote, build_distribution, ladder_to_distribution, pick_price
from rate_odds.fetch import kalshi as kx
from rate_odds.fetch import polymarket as pmk
from rate_odds.fetch.nyfed import EffrObs

log = logging.getLogger(__name__)

CB = "fed"


@dataclass
class Inputs:
    asof: date
    meetings: list[Meeting]
    effr: list[EffrObs]                          # sorted by date, at least 1 row
    zq_close: dict[tuple[int, int], tuple[float, bool]]   # (y, m) -> (price, stale)
    kalshi_decision_events: list[dict] = field(default_factory=list)
    kalshi_ladder_events: list[dict] = field(default_factory=list)
    polymarket_events: list[dict] = field(default_factory=list)
    raw_paths: dict[str, str] = field(default_factory=dict)


@dataclass
class Output:
    rows: dict[str, list[dict]]
    warnings: list[str]


def _method_cfg(cfg: dict) -> dict:
    return cfg.get("method", {})


def compute(inp: Inputs, cfg: dict) -> Output:
    mcfg = _method_cfg(cfg)
    open_bp = int(mcfg.get("open_bucket_bp", 50))
    max_spread = float(mcfg.get("max_spread_for_mid", 0.10))
    ok = tuple(mcfg.get("overround_ok", [0.95, 1.10]))
    late_min = int(mcfg.get("late_month_min_days", 8))
    lookback = int(cfg.get("rates", {}).get("nyfed", {}).get("spread_lookback_bd", 20))
    asof_s = inp.asof.isoformat()
    warnings: list[str] = []
    rows: dict[str, list[dict]] = {t: [] for t in ("meetings", "pm_quotes", "pm_dist", "rates_inputs", "rates_implied", "gaps")}

    for m in inp.meetings:
        rows["meetings"].append({
            "cb": CB, "meeting_id": m.meeting_id, "decision_date": m.decision_date.isoformat(),
            "effective_date": m.effective_date.isoformat(), "status": m.status,
            "source_url": m.source_url, "retrieved_on": m.retrieved_on})
    upcoming = upcoming_decisions(inp.meetings, inp.asof)

    # ---- rates leg -------------------------------------------------------------------
    latest = inp.effr[-1]
    window = inp.effr[-lookback:]
    spread = effr_lower_bound_spread([o.effr for o in window], [o.target_low for o in window])
    rows["rates_inputs"].append({"asof_date": asof_s, "source": "nyfed", "instrument": "EFFR",
                                 "contract_or_tenor": latest.date.isoformat(), "value": latest.effr,
                                 "unit": "pct", "stale_flag": 0})
    rows["rates_inputs"].append({"asof_date": asof_s, "source": "nyfed", "instrument": "EFFR_minus_lower_bound",
                                 "contract_or_tenor": f"trailing_{len(window)}bd", "value": spread,
                                 "unit": "pct", "stale_flag": 0})
    month_avg: dict[tuple[int, int], float] = {}
    for ym in zq_months(inp.asof, 18):
        if ym not in inp.zq_close:
            break
        price, stale = inp.zq_close[ym]
        month_avg[ym] = implied_avg_rate(price)
        if stale:
            warnings.append(f"{zq_ticker(*ym)} close looks stale (zero volume, unchanged)")
        rows["rates_inputs"].append({"asof_date": asof_s, "source": "yahoo", "instrument": "ZQ",
                                     "contract_or_tenor": zq_ticker(*ym), "value": price,
                                     "unit": "price", "stale_flag": int(stale)})

    fw = fedwatch_path(inp.asof, latest.effr, month_avg,
                       {m.decision_date: m.effective_date for m in upcoming}, late_min)
    warnings.extend(fw.notes)
    per_meeting = [two_bucket(x.expected_delta_bp) for x in fw.meetings]
    cumulative = cumulative_distributions(per_meeting)
    path = target_upper_path(latest.target_high, [x.expected_delta_bp for x in fw.meetings])
    width = latest.target_high - latest.target_low
    rates_by_meeting: dict[str, tuple[float, dict[float, float]]] = {}
    for x, pm_, cum, (before, after) in zip(fw.meetings, per_meeting, cumulative, path):
        mid = f"FED-{x.decision_date.isoformat()}"
        upper_via_spread = x.rate_end - spread + width
        if abs(upper_via_spread - after) > 0.03:
            warnings.append(f"{mid}: target path {after:.3f} vs spread-translated {upper_via_spread:.3f} differ >3bp")
        rates_by_meeting[mid] = (x.expected_delta_bp, pm_)
        rows["rates_implied"].append({
            "asof_date": asof_s, "cb": CB, "meeting_id": mid, "method": "fedwatch_zq",
            "rate_before": round(before, 6), "rate_after_exp": round(after, 6),
            "expected_delta_bp": round(x.expected_delta_bp, 4),
            "p_buckets_json": json.dumps({
                "per_meeting": {str(k): v for k, v in pm_.items()},
                "cumulative": {str(k): v for k, v in cum.items()},
                "effr_start": x.rate_start, "effr_end": x.rate_end,
                "upper_via_spread": upper_via_spread, "N": x.days_before, "M": x.days_after}),
            "rule_used": x.rule_used})

    # ---- prediction-market legs --------------------------------------------------------
    pm_expected: dict[tuple[str, str], float] = {}
    pm_dists: dict[tuple[str, str], Any] = {}
    ts_now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    def add_dist(venue: str, mid: str, quotes: list[Quote], market_ids: list[str]) -> None:
        try:
            dist = build_distribution(quotes, open_bp, max_spread, ok)
        except ValueError as e:
            warnings.append(f"{venue} {mid}: {e}")
            return
        for f_ in dist.flags:
            warnings.append(f"{venue} {mid}: {f_}")
        pm_expected[(venue, mid)] = dist.expected_delta_bp
        pm_dists[(venue, mid)] = dist
        for q, mkt in zip(quotes, market_ids):
            rows["pm_quotes"].append({
                "ts_utc": ts_now, "venue": venue, "cb": CB, "meeting_id": mid, "market_id": mkt,
                "outcome_label": q.label, "delta_bp_low": q.bucket.low, "delta_bp_high": q.bucket.high,
                "yes_bid": q.yes_bid, "yes_ask": q.yes_ask, "last": q.last, "volume": q.volume,
                "open_interest": q.open_interest, "raw_path": inp.raw_paths.get(venue)})
        for b, pr, pn in zip(dist.buckets, dist.prob_raw, dist.prob_norm):
            rows["pm_dist"].append({
                "asof_date": asof_s, "venue": venue, "cb": CB, "meeting_id": mid,
                "bucket_bp": b.value(open_bp), "prob_norm": pn, "prob_raw": pr,
                "overround": dist.overround, "expected_delta_bp": dist.expected_delta_bp})

    for ev in inp.kalshi_decision_events:
        d = kx.event_decision_date(ev)
        mtg = meeting_by_date(inp.meetings, d) if d else None
        if mtg is None or not mtg.has_decision:
            warnings.append(f"kalshi {ev.get('event_ticker')}: {d} is not an FOMC decision date in meetings.yaml; skipped")
            continue
        if mtg not in upcoming:
            continue
        quotes, ids = [], []
        for mk in ev.get("markets", []):
            try:
                b = kalshi_decision_bucket(mk.get("custom_strike"), mk.get("rules_primary"))
            except BucketParseError as e:
                warnings.append(f"kalshi {mk.get('ticker')}: {e}")
                continue
            p = kx.market_prices(mk)
            quotes.append(Quote(mk.get("yes_sub_title") or mk.get("ticker"), b, p["yes_bid"], p["yes_ask"],
                                p["last"], p["volume"], p["open_interest"]))
            ids.append(mk["ticker"])
        if quotes:
            add_dist("kalshi", mtg.meeting_id, quotes, ids)

    # KXFED ladder -> expected upper bound after each meeting -> incremental change
    ladder_upper: dict[str, float] = {}
    ladder_q: dict[str, tuple[int, float]] = {}   # meeting -> (violations, share of strikes on last trade)
    for ev in inp.kalshi_ladder_events:
        d = kx.event_decision_date(ev)
        mtg = meeting_by_date(inp.meetings, d) if d else None
        if mtg is None or not mtg.has_decision or mtg not in upcoming:
            if mtg is None or not mtg.has_decision:
                warnings.append(f"kalshi {ev.get('event_ticker')}: {d} is not an FOMC decision date; skipped")
            continue
        strikes, surv, n_last = [], [], 0
        for mk in ev.get("markets", []):
            t = mk.get("floor_strike")
            if t is None or mk.get("strike_type") != "greater":
                continue
            p = kx.market_prices(mk)
            pick = pick_price(p["yes_bid"], p["yes_ask"], p["last"], max_spread)
            if pick.price is None:
                continue
            strikes.append(float(t))
            surv.append(pick.price)
            n_last += pick.source != "mid"
        if len(strikes) >= 2:
            lad = ladder_to_distribution(strikes, surv)
            if lad.violations:
                warnings.append(f"kalshi_kxfed {mtg.meeting_id}: {lad.violations} monotonicity violation(s) fixed")
            ladder_upper[mtg.meeting_id] = lad.expected_upper
            ladder_q[mtg.meeting_id] = (lad.violations, n_last / len(strikes))
            for u, p_ in zip(lad.upper_bounds, lad.probs):
                rows["pm_dist"].append({
                    "asof_date": asof_s, "venue": "kalshi_kxfed", "cb": CB, "meeting_id": mtg.meeting_id,
                    "bucket_bp": round((u - latest.target_high) * 100, 4),  # cumulative vs current upper
                    "prob_norm": p_, "prob_raw": None, "overround": None, "expected_delta_bp": None})
    prev_upper = latest.target_high
    for mtg in upcoming:
        if mtg.meeting_id not in ladder_upper:
            break  # increments need an unbroken chain from today
        inc = (ladder_upper[mtg.meeting_id] - prev_upper) * 100
        pm_expected[("kalshi_kxfed", mtg.meeting_id)] = inc
        prev_upper = ladder_upper[mtg.meeting_id]
        for r in rows["pm_dist"]:
            if r["venue"] == "kalshi_kxfed" and r["meeting_id"] == mtg.meeting_id:
                r["expected_delta_bp"] = inc

    title_re = re.compile(cfg.get("polymarket", {}).get("fed_event_title_regex", r"^Fed Decision in [A-Za-z]+\??$"))
    meeting_re = cfg.get("polymarket", {}).get("fed_meeting_regex", r"prior to the Federal Reserve's ([A-Za-z]+ \d{4}) meeting")
    seen_poly: set[str] = set()
    for ev in inp.polymarket_events:
        if not title_re.match(ev.get("title", "")):
            continue
        ym = pmk.event_meeting_month(ev, meeting_re)
        mtg = meeting_by_month(inp.meetings, *ym) if ym else None
        if mtg is None:
            warnings.append(f"polymarket {ev.get('slug')}: no unique FOMC decision for {ym}; skipped")
            continue
        if mtg not in upcoming or mtg.meeting_id in seen_poly:
            continue
        seen_poly.add(mtg.meeting_id)
        quotes, ids = [], []
        for mk in ev.get("markets", []):
            if mk.get("closed"):
                continue
            try:
                b = polymarket_label_bucket(mk.get("groupItemTitle", ""))
            except BucketParseError as e:
                warnings.append(f"polymarket {mk.get('slug')}: {e}")
                continue
            p = pmk.market_prices(mk)
            quotes.append(Quote(mk["groupItemTitle"], b, p["yes_bid"], p["yes_ask"], p["last"], p["volume"], None))
            ids.append(str(mk.get("conditionId") or mk.get("id")))
        if quotes:
            add_dist("polymarket", mtg.meeting_id, quotes, ids)

    qcfg = cfg.get("quality", {})
    ladder_low_so_far = False   # KXFED increments chain, so one bad ladder taints the ones after it

    def quality(venue: str, mid: str, g: float) -> tuple[str, list[str]]:
        nonlocal ladder_low_so_far
        if venue == "kalshi_kxfed":
            v, share = ladder_q.get(mid, (0, 0.0))
            label, notes = assess(QualityInputs(venue, g, ladder_violations=v, ladder_last_trade_share=share,
                                                upstream_low=ladder_low_so_far), ok, qcfg)
            ladder_low_so_far = ladder_low_so_far or (label == "low" and not (len(notes) == 1 and "larger than one" in notes[0]))
            return label, notes
        dist = pm_dists.get((venue, mid))
        vol = None
        if dist is not None:
            vol = sum(r["volume"] or 0 for r in rows["pm_quotes"] if r["venue"] == venue and r["meeting_id"] == mid)
        return assess(QualityInputs(venue, g, overround=dist.overround if dist else None,
                                    last_trade_mass=dist.last_trade_mass if dist else None,
                                    total_volume=vol), ok, qcfg)

    # ---- gaps ---------------------------------------------------------------------------
    order = {m.meeting_id: i for i, m in enumerate(upcoming)}
    for (venue, mid), e_pm in sorted(pm_expected.items(), key=lambda kv: (kv[0][0], order.get(kv[0][1], 99))):
        if mid not in rates_by_meeting:
            warnings.append(f"{venue} {mid}: no rates-implied value (futures coverage?)")
            continue
        e_rates, rates_split = rates_by_meeting[mid]
        gpp, tail = (None, None)
        if (venue, mid) in pm_dists:
            gpp, tail = gap_pp(pm_dists[(venue, mid)], rates_split, open_bp)
        g = gap_bp(e_pm, e_rates)
        label, notes = quality(venue, mid, g)
        rows["gaps"].append({
            "asof_date": asof_s, "cb": CB, "meeting_id": mid, "venue": venue,
            "gap_bp": round(g, 4),
            "gap_pp": None if gpp is None else round(gpp, 4),
            "tail_mass_pm": None if tail is None else round(tail, 6),
            "cross_venue_bp": None,
            "quality": label, "quality_notes": "; ".join(notes) or None})
    for r in rows["gaps"]:
        if r["venue"] in ("kalshi", "polymarket"):
            cv = cross_venue_bp(pm_expected.get(("kalshi", r["meeting_id"])),
                                pm_expected.get(("polymarket", r["meeting_id"])))
            r["cross_venue_bp"] = None if cv is None else round(cv, 4)
    return Output(rows, warnings)


# ---- network side (runs on the user's machine) ------------------------------------------

def gather(asof: date, cfg: dict, raw_base: Path) -> Inputs:
    from rate_odds.fetch.http import HttpClient, dump_json
    from rate_odds.fetch.nyfed import NyFedClient, parse_effr
    from rate_odds.fetch.zq_futures import fetch_history

    h = cfg["http"]
    def client(rate: float) -> HttpClient:
        return HttpClient(rate, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])

    meetings = load_meetings("fed")
    raw: dict[str, str] = {}

    ny = cfg["rates"]["nyfed"]
    nyc = NyFedClient(client(5), ny["latest_url"], ny["effr_search_url"])
    hist = nyc.effr_history(asof - timedelta(days=45), asof)
    raw["nyfed"] = str(dump_json(raw_base, asof, "nyfed_effr_history", hist))
    effr = parse_effr(hist) or parse_effr(nyc.latest())
    if not effr:
        raise RuntimeError("NY Fed returned no EFFR rows; try the FRED fallback (fetch/fred.py)")

    zq: dict[tuple[int, int], tuple[float, bool]] = {}
    zq_dump = {}
    for ym in zq_months(asof, cfg["rates"]["zq"]["months_forward"]):
        t = zq_ticker(*ym, cfg["rates"]["zq"]["ticker_template"])
        bars = [b for b in fetch_history(t, period="1mo") if b.date <= asof]
        if not bars:
            log.info("Yahoo has no data for %s, so futures-implied values stop at the month before. "
                     "Later meetings get prediction-market numbers only.", t)
            break
        zq[ym] = (bars[-1].close, bars[-1].stale)
        zq_dump[t] = [[b.date.isoformat(), b.close, b.volume, b.stale] for b in bars]
    raw["yahoo"] = str(dump_json(raw_base, asof, "zq_closes", zq_dump))

    k = cfg["kalshi"]
    kc = kx.KalshiClient(client(k["max_requests_per_s"]), k["base_url"])
    dec = kc.events(k["series"]["fed_decision"])
    lad = kc.events(k["series"]["fed_ladder"])
    raw["kalshi"] = str(dump_json(raw_base, asof, "kalshi_fed_events", {"decision": dec, "ladder": lad}))

    p = cfg["polymarket"]
    pc = pmk.PolymarketClient(client(p["max_requests_per_s"]), p["gamma_url"], p["clob_url"])
    poly = pc.search_events(p["fed_search_query"])
    raw["polymarket"] = str(dump_json(raw_base, asof, "polymarket_fed_events", poly))

    return Inputs(asof, meetings, effr, zq, dec, lad, poly, raw)


def run(asof: date | None = None) -> Output:
    from rate_odds.config import repo_path, sources
    from rate_odds.store.db import connect, upsert

    cfg = sources()
    asof = asof or date.today()
    inp = gather(asof, cfg, repo_path(cfg["paths"]["raw_dir"]))
    out = compute(inp, cfg)
    con = connect(repo_path(cfg["paths"]["db_path"]))
    for table, rs in out.rows.items():
        n = upsert(con, table, rs)
        log.info("%s: %d rows", table, n)
    con.close()
    for w in out.warnings:
        log.warning(w)
    return out


def summary(out: Output) -> str:
    rates = {r["meeting_id"]: r for r in out.rows["rates_implied"]}
    gaps: dict[str, dict[str, float]] = {}
    for g in out.rows["gaps"]:
        gaps.setdefault(g["meeting_id"], {})[g["venue"]] = (g["gap_bp"], g.get("quality"))
    lines = [f"{'meeting':<16}{'E_fut[d] bp':>12}{'rule':>16}  gap_bp by venue (PM - futures)"]
    for mid, r in rates.items():
        gv = ", ".join(f"{v}={x:+.1f}{'?' if q == 'low' else ''}" for v, (x, q) in sorted(gaps.get(mid, {}).items())) or "-"
        lines.append(f"{mid:<16}{r['expected_delta_bp']:>12.1f}{r['rule_used']:>16}  {gv}")
    lines.append("? = low confidence (thin or stale prediction-market prices); see gaps.quality_notes")
    return "\n".join(lines)
