"""Daily Bank of England pipeline (Phase 2): OIS curve + IADB -> expected Bank Rate per MPC meeting,
Polymarket (and Kalshi, if a series is configured) bucket odds -> gaps.

`compute_boe()` is pure; `gather_boe()` does the network calls on the user's machine.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from rate_odds.calendars import Meeting, load_meetings, meeting_by_date, upcoming_decisions
from rate_odds.compare.gap import cross_venue_bp, gap_bp, gap_pp
from rate_odds.compare.quality import QualityInputs, assess
from rate_odds.derive.buckets import BucketParseError, kalshi_decision_bucket, polymarket_label_bucket
from rate_odds.derive.fedwatch import two_bucket
from rate_odds.derive.ois_path import ois_path, sonia_bank_rate_spread
from rate_odds.derive.pm_distribution import Quote, build_distribution
from rate_odds.fetch import kalshi as kx
from rate_odds.fetch import polymarket as pmk
from rate_odds.fetch.boe_curve import ForwardCurve
from rate_odds.fetch.boe_iadb import BoeRateObs, infer_effective_lag

log = logging.getLogger(__name__)

CB = "boe"
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


@dataclass
class BoeInputs:
    asof: date
    meetings: list[Meeting]
    curve: ForwardCurve                       # latest curve (dated T-1)
    rates: list[BoeRateObs]                   # IADB Bank Rate + SONIA, sorted
    polymarket_events: list[dict] = field(default_factory=list)
    kalshi_events: list[dict] = field(default_factory=list)
    raw_paths: dict[str, str] = field(default_factory=dict)


@dataclass
class BoeOutput:
    rows: dict[str, list[dict]]
    warnings: list[str]


def polymarket_boe_meeting(event: dict, meetings: list[Meeting], title_regex: str) -> Meeting | None:
    """'Bank of England decision in <Month>?' -> the MPC decision in that month. The year comes from
    the event's endDate (the event closes on or shortly after the decision)."""
    m = re.match(title_regex, event.get("title", ""), re.I)
    if not m:
        return None
    month = MONTHS.get(m.group(1).lower())
    end = event.get("endDate")
    if not month or not end:
        return None
    end_d = datetime.fromisoformat(end.replace("Z", "+00:00")).date()
    hits = [x for x in meetings if x.has_decision and x.decision_date.month == month
            and -3 <= (end_d - x.decision_date).days <= 60]
    return hits[0] if len(hits) == 1 else None


def compute_boe(inp: BoeInputs, cfg: dict) -> BoeOutput:
    mcfg = cfg.get("method", {})
    open_bp = int(mcfg.get("open_bucket_bp", 50))
    max_spread = float(mcfg.get("max_spread_for_mid", 0.10))
    ok = tuple(mcfg.get("overround_ok", [0.95, 1.10]))
    bcfg = cfg.get("boe", {})
    lookback = int(bcfg.get("spread_lookback_bd", 20))
    qcfg = cfg.get("quality", {})
    asof_s = inp.asof.isoformat()
    warnings: list[str] = []
    rows: dict[str, list[dict]] = {t: [] for t in ("meetings", "pm_quotes", "pm_dist", "rates_inputs", "rates_implied", "gaps")}

    for m in inp.meetings:
        rows["meetings"].append({
            "cb": CB, "meeting_id": m.meeting_id, "decision_date": m.decision_date.isoformat(),
            "effective_date": m.effective_date.isoformat(), "status": m.status,
            "source_url": m.source_url, "retrieved_on": m.retrieved_on})
    upcoming = upcoming_decisions(inp.meetings, inp.asof)

    # ---- data-quality checks on the rates inputs --------------------------------------
    lag_seen = infer_effective_lag(inp.rates, [m.decision_date for m in inp.meetings])
    for d, lag in lag_seen.items():
        cfg_lag = (meeting_by_date(inp.meetings, d).effective_date - d).days
        if lag != cfg_lag:
            warnings.append(f"BoE {d}: IADB shows the new Bank Rate {lag} day(s) after the decision, "
                            f"config assumes {cfg_lag}; update effective_lag_days in meetings.yaml")
    prev_bd = inp.asof - timedelta(days=1)
    while prev_bd.weekday() >= 5:
        prev_bd -= timedelta(days=1)
    if inp.curve.curve_date < prev_bd:
        warnings.append(f"BoE curve dated {inp.curve.curve_date}, expected {prev_bd} (previous business day)")

    # ---- rates leg -------------------------------------------------------------------
    both = [o for o in inp.rates if o.bank_rate is not None and o.sonia is not None]
    window = both[-lookback:]
    if not window:
        raise ValueError("no IADB rows with both Bank Rate and SONIA")
    spread = sonia_bank_rate_spread([o.sonia for o in window], [o.bank_rate for o in window])
    current = [o for o in inp.rates if o.bank_rate is not None][-1].bank_rate
    rows["rates_inputs"] += [
        {"asof_date": asof_s, "source": "boe_iadb", "instrument": "BankRate", "contract_or_tenor": window[-1].date.isoformat(),
         "value": current, "unit": "pct", "stale_flag": 0},
        {"asof_date": asof_s, "source": "boe_iadb", "instrument": "SONIA_minus_BankRate",
         "contract_or_tenor": f"trailing_{len(window)}bd", "value": spread, "unit": "pct", "stale_flag": 0},
    ]
    for mth, f in zip(inp.curve.maturities_months, inp.curve.rates_pct):
        rows["rates_inputs"].append({"asof_date": asof_s, "source": "boe_ois", "instrument": "inst_fwd_cc",
                                     "contract_or_tenor": f"{inp.curve.curve_date.isoformat()}_{mth:g}m",
                                     "value": f, "unit": "pct", "stale_flag": 0})

    res = ois_path(inp.curve.curve_date, inp.curve.maturities_months, inp.curve.rates_pct,
                   {m.decision_date: m.effective_date for m in upcoming}, spread, current)
    warnings.extend(f"BoE {n}" for n in res.notes)
    rates_by_meeting: dict[str, tuple[float, dict[float, float]]] = {}
    for x in res.meetings:
        mid = f"BOE-{x.decision_date.isoformat()}"
        split = two_bucket(x.expected_delta_bp)
        rates_by_meeting[mid] = (x.expected_delta_bp, split)
        rows["rates_implied"].append({
            "asof_date": asof_s, "cb": CB, "meeting_id": mid, "method": "boe_ois_fwd",
            "rate_before": round(x.previous_rate, 6), "rate_after_exp": round(x.expected_rate, 6),
            "expected_delta_bp": round(x.expected_delta_bp, 4),
            "p_buckets_json": json.dumps({"per_meeting": {str(k): v for k, v in split.items()},
                                          "window": [x.window_start.isoformat(), x.window_end.isoformat()],
                                          "mean_overnight": x.mean_overnight, "spread": spread,
                                          "curve_date": inp.curve.curve_date.isoformat()}),
            "rule_used": "window_mean"})

    # ---- prediction-market legs --------------------------------------------------------
    ts_now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    dists: dict[tuple[str, str], object] = {}

    def add(venue: str, mtg: Meeting, quotes: list[Quote], ids: list[str]) -> None:
        if not quotes or mtg not in upcoming or (venue, mtg.meeting_id) in dists:
            return
        try:
            dist = build_distribution(quotes, open_bp, max_spread, ok)
        except ValueError as e:
            warnings.append(f"{venue} {mtg.meeting_id}: {e}")
            return
        warnings.extend(f"{venue} {mtg.meeting_id}: {f_}" for f_ in dist.flags)
        dists[(venue, mtg.meeting_id)] = dist
        for q, mkt in zip(quotes, ids):
            rows["pm_quotes"].append({
                "ts_utc": ts_now, "venue": venue, "cb": CB, "meeting_id": mtg.meeting_id, "market_id": mkt,
                "outcome_label": q.label, "delta_bp_low": q.bucket.low, "delta_bp_high": q.bucket.high,
                "yes_bid": q.yes_bid, "yes_ask": q.yes_ask, "last": q.last, "volume": q.volume,
                "open_interest": q.open_interest, "raw_path": inp.raw_paths.get(venue)})
        for b, pr, pn in zip(dist.buckets, dist.prob_raw, dist.prob_norm):
            rows["pm_dist"].append({
                "asof_date": asof_s, "venue": venue, "cb": CB, "meeting_id": mtg.meeting_id,
                "bucket_bp": b.value(open_bp), "prob_norm": pn, "prob_raw": pr,
                "overround": dist.overround, "expected_delta_bp": dist.expected_delta_bp})

    title_re = bcfg.get("polymarket_title_regex", r"^Bank of England decision in ([A-Za-z]+)\??$")
    for ev in inp.polymarket_events:
        if not re.match(title_re, ev.get("title", ""), re.I):
            continue
        mtg = polymarket_boe_meeting(ev, inp.meetings, title_re)
        if mtg is None:
            warnings.append(f"polymarket {ev.get('slug')}: no unique MPC decision matches; skipped")
            continue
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
        add("polymarket", mtg, quotes, ids)

    for ev in inp.kalshi_events:
        d = kx.event_decision_date(ev)
        mtg = meeting_by_date(inp.meetings, d) if d else None
        if mtg is None or not mtg.has_decision:
            warnings.append(f"kalshi {ev.get('event_ticker')}: {d} is not an MPC decision date; skipped")
            continue
        quotes, ids = [], []
        for mk in ev.get("markets", []):
            try:
                b = kalshi_decision_bucket(mk.get("custom_strike"), mk.get("rules_primary"))
            except BucketParseError as e:
                warnings.append(f"kalshi {mk.get('ticker')}: {e}")
                continue
            p = kx.market_prices(mk)
            quotes.append(Quote(mk.get("yes_sub_title") or mk["ticker"], b, p["yes_bid"], p["yes_ask"],
                                p["last"], p["volume"], p["open_interest"]))
            ids.append(mk["ticker"])
        add("kalshi", mtg, quotes, ids)

    # ---- gaps ---------------------------------------------------------------------------
    order = {m.meeting_id: i for i, m in enumerate(upcoming)}
    for (venue, mid), dist in sorted(dists.items(), key=lambda kv: (kv[0][0], order.get(kv[0][1], 99))):
        if mid not in rates_by_meeting:
            warnings.append(f"{venue} {mid}: no OIS-implied value (beyond curve?)")
            continue
        e_rates, split = rates_by_meeting[mid]
        g = gap_bp(dist.expected_delta_bp, e_rates)
        gpp, tail = gap_pp(dist, split, open_bp)
        vol = sum(r["volume"] or 0 for r in rows["pm_quotes"] if r["venue"] == venue and r["meeting_id"] == mid)
        label, notes = assess(QualityInputs(venue, g, overround=dist.overround, last_trade_mass=dist.last_trade_mass,
                                            total_volume=vol), ok, qcfg)
        if order.get(mid) == 0:
            notes = notes + ["first MPC meeting: OIS estimate least reliable (smoothed curve), shown for reference"]
        rows["gaps"].append({
            "asof_date": asof_s, "cb": CB, "meeting_id": mid, "venue": venue, "gap_bp": round(g, 4),
            "gap_pp": None if gpp is None else round(gpp, 4),
            "tail_mass_pm": None if tail is None else round(tail, 6),
            "cross_venue_bp": None, "quality": label, "quality_notes": "; ".join(notes) or None})
    for r in rows["gaps"]:
        k, p = dists.get(("kalshi", r["meeting_id"])), dists.get(("polymarket", r["meeting_id"]))
        cv = cross_venue_bp(k.expected_delta_bp if k else None, p.expected_delta_bp if p else None)
        r["cross_venue_bp"] = None if cv is None else round(cv, 4)
    return BoeOutput(rows, warnings)


# ---- network side (runs on the user's machine) ------------------------------------------

def gather_boe(asof: date, cfg: dict, raw_base: Path) -> BoeInputs:
    from rate_odds.fetch.boe_curve import fetch_zip, parse_zip
    from rate_odds.fetch.boe_iadb import fetch_iadb, parse_iadb_csv
    from rate_odds.fetch.http import HttpClient, dump_json, raw_dir

    h = cfg["http"]
    def client(rate: float, accept: str = "*/*") -> HttpClient:
        c = HttpClient(rate, h["user_agent"], h["timeout_s"], h["max_retries"], h["backoff_base_s"])
        c.session.headers["Accept"] = accept
        return c

    b = cfg["boe"]
    raw: dict[str, str] = {}
    content = fetch_zip(client(2), b["ois_latest_zip"])
    zpath = raw_dir(raw_base, asof) / "boe_ois_latest.zip"
    zpath.write_bytes(content)
    raw["boe_ois"] = str(zpath)
    curves = [c for c in parse_zip(content) if c.curve_date <= asof]
    if not curves:
        raise RuntimeError("BoE OIS workbook has no curve dated on or before today")
    curve = curves[-1]

    text = fetch_iadb(client(2, "text/csv,*/*"), b["iadb_csv"], asof - timedelta(days=60))
    (raw_dir(raw_base, asof) / "boe_iadb.csv").write_text(text, encoding="utf-8")
    rates = parse_iadb_csv(text)

    p = cfg["polymarket"]
    pc = pmk.PolymarketClient(client(p["max_requests_per_s"], "application/json"), p["gamma_url"], p["clob_url"])
    poly = pc.search_events(b.get("polymarket_search_query", "bank of england decision"))
    raw["polymarket"] = str(dump_json(raw_base, asof, "polymarket_boe_events", poly))

    kalshi_events: list[dict] = []
    series = cfg["kalshi"]["series"].get("boe_decision")
    if series:
        kc = kx.KalshiClient(client(cfg["kalshi"]["max_requests_per_s"], "application/json"), cfg["kalshi"]["base_url"])
        kalshi_events = kc.events(series)
        raw["kalshi"] = str(dump_json(raw_base, asof, "kalshi_boe_events", kalshi_events))
    return BoeInputs(asof, load_meetings("boe"), curve, rates, poly, kalshi_events, raw)


def run_boe(asof: date | None = None) -> BoeOutput:
    from rate_odds.config import repo_path, sources
    from rate_odds.store.db import connect, upsert

    cfg = sources()
    asof = asof or date.today()
    out = compute_boe(gather_boe(asof, cfg, repo_path(cfg["paths"]["raw_dir"])), cfg)
    con = connect(repo_path(cfg["paths"]["db_path"]))
    for table, rs in out.rows.items():
        log.info("boe %s: %d rows", table, upsert(con, table, rs))
    con.close()
    for w in out.warnings:
        log.warning(w)
    return out


def summary_boe(out: BoeOutput) -> str:
    gaps: dict[str, list[str]] = {}
    for g in out.rows["gaps"]:
        gaps.setdefault(g["meeting_id"], []).append(
            f"{g['venue']}={g['gap_bp']:+.1f}{'?' if g['quality'] == 'low' else ''}")
    lines = [f"{'meeting':<16}{'E_ois[d] bp':>12}  gap_bp by venue (PM - OIS)"]
    for r in out.rows["rates_implied"]:
        lines.append(f"{r['meeting_id']:<16}{r['expected_delta_bp']:>12.1f}  {', '.join(gaps.get(r['meeting_id'], [])) or '-'}")
    lines.append("? = low confidence; see gaps.quality_notes")
    return "\n".join(lines)
