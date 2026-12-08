# CLAUDE.md — rate-odds-tracker

## 0. Who / what / framing
- Owner: Ethen Paheerathan (LSE Economics, yr 2). Repo: github.com/EthenPaheerathan/rate-odds-tracker.
- Environment: Windows, Claude Code desktop app, existing venv + .gitignore + README placeholder. Use pathlib everywhere; PowerShell for scripts; no bash-only tooling.
- GOAL: Measure where and by how much prediction markets (Kalshi, Polymarket) disagree with interest-rate markets (fed funds futures / OIS) about central-bank policy decisions at upcoming meetings, and track the gap daily over time.
- THIS IS A MEASUREMENT/ANALYSIS TOOL. It is NOT a betting, trading or arbitrage bot. Never add order placement, authenticated trading endpoints, or "signals". Wording in UI/README: "gap", "disagreement", "divergence" — never "edge", "opportunity", "trade".
- Budget: £0. Only free/public data. No paid APIs (CME FedWatch API, DataMine, ICE) — replicate methods instead.

## 1. Data sources (config-driven; put every URL/ticker in config/sources.yaml)

### Prediction markets
Kalshi (no auth for reads)
- BASE = https://external-api.kalshi.com/trade-api/v2  (older docs use api.elections.kalshi.com — keep configurable)
- Discovery: GET /events?series_ticker=KXFEDDECISION&with_nested_markets=true&status=open ; GET /events/{event_ticker}
- Quotes: GET /markets/{ticker}  (yes_bid_dollars / yes_ask_dollars / last price / volume / open_interest; parse old+new *_fp field names defensively)
- History: GET /series/{series}/markets/{ticker}/candlesticks?start_ts&end_ts&period_interval=1440 (or 60)
- Settled/old: GET /historical/cutoff, then /historical/markets/{ticker} and /historical/markets/{ticker}/candlesticks
- Series: KXFEDDECISION (per-meeting; market suffixes H0, C25, C26, H25, H26 = hold, cut25, cut>25, hike25, hike>25 — parse rules_primary text to set bucket bounds, do not trust titles), KXFED (upper-bound ladder "strictly greater than T%" → survival function). VERIFY LIVE in Phase 1; discover BoE/ECB/BoJ series via GET /series + keyword search (BoE on Kalshi is UNVERIFIED).
- Throttle ≤5 req/s; exponential backoff on 429.

Polymarket (no auth for reads)
- GAMMA = https://gamma-api.polymarket.com : /public-search?q=, /events/keyset, /markets/keyset, event by slug; read clobTokenIds (JSON string [YES, NO]) + conditionId; pass closed=true for resolved markets.
- CLOB = https://clob.polymarket.com : /midpoint?token_id=, /book?token_id=, /prices-history?market={YES_TOKEN_ID}&startTs&endTs&fidelity=1440 (or 60).
- Known quirks: interval=1w needs fidelity>=5, 1m needs >=10; interval=max + fine fidelity may return []; long ranges may truncate → chunk requests by explicit startTs/endTs and assert coverage.
- Limits: Gamma /markets 300/10s, /events 500/10s; CLOB /prices-history 1000/10s.
- Markets: Fed per-meeting, BoE "Bank of England decision in <Month>?" (buckets 50+ dec / 25 dec / no change / 25 inc ...), ECB, BoJ. Map outcome labels → (delta_bp_low, delta_bp_high) via a tested parser.

### Rates side
Fed
- ZQ futures daily close per contract via yfinance: tickers ZQ{MonthCode}{YY}.CBT (F,G,H,J,K,M,N,Q,U,V,X,Z), e.g. ZQZ26.CBT, ZQF27.CBT … 18 months forward. Flag stale rows (volume==0 and unchanged price). Personal-use data: never commit.
- EFFR + target range: NY Fed (no key) https://markets.newyorkfed.org/api/rates/all/latest.json ; history /api/rates/unsecured/effr/search.json?startdate=MM/DD/YYYY&enddate=MM/DD/YYYY. Fallback FRED (free key in .env FRED_API_KEY): DFEDTARU, DFEDTARL, EFFR, DFF, IORB, SOFR via https://api.stlouisfed.org/fred/series/observations?series_id=..&api_key=..&file_type=json
- Cross-check: Atlanta Fed Market Probability Tracker "MPT Historical Data" download (SOFR-options distributions, quarterly) — https://www.atlantafed.org/research-and-data/data/market-probability-tracker
- Manual check only: CME FedWatch website (do NOT scrape).

BoE
- OIS instantaneous forward curve (daily, published by ~noon next business day, xlsx in zip, monthly short-end grid, continuously compounded, Act/365):
  latest: https://www.bankofengland.co.uk/-/media/boe/files/statistics/yield-curves/latest-yield-curve-data.zip
  archive: https://www.bankofengland.co.uk/-/media/boe/files/statistics/yield-curves/oisddata.zip
  Parse the OIS "forward" short-end sheet; inspect sheet names at runtime and fail loudly if layout changes.
- Bank Rate + SONIA: IADB CSV https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2025&Dateto=now&SeriesCodes=IUDBEDR,IUDSOIA&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N  (validate it's CSV, not an HTML error page with HTTP 200)
- SONIA futures: no free source → not used.

ECB/BoJ/BoC/RBA (Phase 5): free OIS curves UNVERIFIED. Start with PM-only views + official policy-rate anchors; add a rates leg only once a free curve source is verified (candidate: ECB Data Portal €STR + euro-area AAA curve, labelled as a biased proxy).

## 2. Calendars — config/meetings.yaml (hand-maintained, with source_url, retrieved_on, status: tentative|confirmed|no_decision|held)
FOMC (decision = day 2, 14:00 ET; effective next day):
2026-12-09; 2027-01-27, 2027-03-17, 2027-04-28, 2027-06-09, 2027-07-28, 2027-09-15, 2027-10-27 (STRATEGY MEETING — no_decision, exclude), 2027-11-17; next 2028-01-26.
Source: Fed revised tentative 2027 schedule, 12 Nov 2026 (federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm). NOTE: there is NO Dec-2027 FOMC decision; many third-party sites are outdated.
BoE MPC (announcement Thursdays 12:00 UK): 2026-12-17; 2027-02-04, 03-18, 04-29, 06-17, 07-29, 09-16, 11-04, 12-16 (provisional; BoE "MPC dates for 2027", 18 Dec 2025).
Effective-date rule for BoE: verify empirically from IUDBEDR around 2026-11-05 and encode.

## 3. Methodology (implement in src/rate_odds/derive/, each function pure + unit-tested)

### 3a. Prediction market → distribution
- p_raw_i = (yes_bid + yes_ask)/2 if both present and spread <= 0.10, else last trade (flag).
- overround = Σ p_raw_i; p_i = p_raw_i / overround (store both).
- Bucket values Δ_i in bp: hold 0, ±25, open-ended buckets ±50 (configurable; run sensitivity ±75).
- E_PM[Δ] = Σ p_i Δ_i ; E_PM[rate_after] = rate_before + E_PM[Δ].
- Kalshi KXFED ladder: S(T)=P(upper>T); P(upper=T)=S(T−0.25)−S(T); enforce monotone S (isotonic fix) and log violations.

### 3b. Fed futures → per-meeting expectation (CME FedWatch method)
- r̄_m = 100 − P_m (ZQ settles on monthly average EFFR, calendar days).
- Start r_start(1) = current EFFR (NY Fed). For each month m in order:
  - no meeting in m: r_end(m) = r̄_m ; next r_start = r̄_m.
  - meeting in m with effective day e (decision day + 1): N = e−1 days at old rate, M = D−N days at new rate:
    r_end = (D·r̄_m − N·r_start)/M.
  - if M < 8 days and m+1 has no meeting: use r_end = r̄_{m+1} instead (log which rule used).
- E_fut[Δ_k] = r_end(k) − r_start(k) (bp). Target-range expectation: add the change to the current range; do NOT compare EFFR level to range midpoint directly — use the EFFR−lower-bound spread (trailing 20 business days, from NY Fed) to translate.
- Two-bucket probabilities: n = floor(|Δ|/25), p = |Δ|/25 − n ; P(n·25 move)=1−p, P((n+1)·25 move)=p, sign from Δ. Chain meetings via binary tree to get cumulative distributions.

### 3c. BoE OIS curve → per-meeting expectation
- f(t): instantaneous forward (cont. comp.) at monthly maturities → overnight simple: f_s = exp(f/365)… use r_on = 365·(exp(f/365)−1) (document choice; diff is <1bp).
- Linear-interpolate to daily t from curve date. Window W_k = [effective_k, effective_{k+1}).
- S_k = mean_{t∈W_k} r_on(t); spread s = trailing-20bd mean(SONIA − BankRate) from IADB.
- E[BankRate after k] = S_k − s ; E[Δ_k] = E_k − E_{k−1} (E_0 = current Bank Rate); two-bucket probs as in 3b.
- Flag: curve is a smoothed spline on a monthly grid; first-meeting estimates are least reliable; curve date is T−1 (align PM price to the curve date's 16:30 London).

### 3d. Gap metrics (src/rate_odds/compare/gap.py)
- PRIMARY gap_bp = E_PM[Δ_k] − E_rates[Δ_k].
- SECONDARY gap_pp = P_PM(two futures-adjacent buckets mass on the 'move' bucket) − P_rates(move); tail_mass_PM = PM mass outside the two adjacent buckets.
- cross_venue_bp = E_Kalshi[Δ] − E_Polymarket[Δ].
- Ex post (after decision): Brier score and log score per source per meeting at horizons 1/7/30/60 days.
- Timestamp alignment: PM price sampled at futures settlement time (US) / 16:30 London (BoE) using hourly history.

## 4. Data model (SQLite at data/rate_odds.sqlite; raw JSON/xlsx in data/raw/YYYY-MM-DD/)
- meetings(cb, meeting_id, decision_date, effective_date, status, source_url, retrieved_on)
- pm_quotes(ts_utc, venue, cb, meeting_id, market_id, outcome_label, delta_bp_low, delta_bp_high, yes_bid, yes_ask, last, volume, open_interest, raw_path)
- pm_dist(asof_date, venue, cb, meeting_id, bucket_bp, prob_norm, prob_raw, overround, expected_delta_bp)
- rates_inputs(asof_date, source, instrument, contract_or_tenor, value, unit, stale_flag)
- rates_implied(asof_date, cb, meeting_id, method, rate_before, rate_after_exp, expected_delta_bp, p_buckets_json, rule_used)
- gaps(asof_date, cb, meeting_id, venue, gap_bp, gap_pp, tail_mass_pm, cross_venue_bp)
- outcomes(cb, meeting_id, actual_delta_bp, source_url)
Primary keys include asof_date; pipeline is idempotent (upsert).

## 5. Folder structure
rate-odds-tracker/
  CLAUDE.md  README.md  pyproject.toml  .env.example  .gitignore (must include data/, .env)
  config/ sources.yaml  meetings.yaml
  src/rate_odds/
    fetch/ kalshi.py polymarket.py zq_futures.py nyfed.py fred.py boe_curve.py boe_iadb.py atlanta_mpt.py
    derive/ pm_distribution.py fedwatch.py ois_path.py buckets.py
    compare/ gap.py scoring.py
    store/ db.py
    calendars.py  pipeline.py  backfill.py
  app/streamlit_app.py
  scripts/ run_daily.ps1  register_task.ps1
  tests/ (pytest; fixtures = saved small JSON/CSV/xlsx samples, no live calls in unit tests)
  data/ (git-ignored)

## 6. Build phases
Phase 1 — Fed end-to-end (do first, finish fully)
 1. Live-probe scripts: confirm Kalshi KXFEDDECISION/KXFED events for 2026-12-09 and 2027 meetings; confirm Polymarket Fed event slugs/token IDs; save fixtures.
 2. Fetchers + raw dumps; SQLite schema; meetings.yaml.
 3. derive/fedwatch.py with tests (hand-calculated cases incl. late-month meeting and the 2027 Oct no-decision meeting).
 4. PM distributions, gap metrics; pipeline.py run once → rows for every upcoming FOMC meeting.
 5. Backfill: Kalshi daily candles + Polymarket prices-history (chunked) + whatever ZQ history yfinance returns (flag stale).
 6. scripts/run_daily.ps1 + register_task.ps1 (Windows Task Scheduler, 22:30 UK daily, "run if missed").
Phase 2 — BoE: boe_curve.py (zip→xlsx→tidy), boe_iadb.py, ois_path.py + tests; Polymarket BoE events (and Kalshi if a series exists); gaps.
Phase 3 — Streamlit dashboard: meeting table (per CB: meeting date, rate before, PM bucket probs by venue, rates-implied probs, E[Δ] each source, gap_bp, overround, liquidity/volume); line chart of gap_bp over time per meeting (plotly), venue toggle, horizon-to-meeting x-axis option; "data as of" stamps and stale warnings.
Phase 4 — README: what it measures; method (formulas above); findings (only derived stats/charts); limitations (two-outcome assumption, premia, smoothing, timing, thin PM liquidity, overround, licence constraints); cite Diercks, Katz & Wright (2026) FEDS 2026-010 and note prior repos (rxj0102/prediction-market-pricing-gap, bkchou/mosi, cme-fedwatch).
Phase 5 — More CBs (ECB, BoJ, then BoC/RBA): PM-only first; add rates leg only with a verified free curve.

## 7. Validation checks (automate where possible)
- Unit: FedWatch formula reproduces hand examples within 0.01bp; probabilities in [0,1]; PM normalised probs sum to 1.
- Sanity vs CME FedWatch website: on 5+ dates, manually record FedWatch next-meeting probabilities into tests/manual_fedwatch.csv; assert |ours − CME| ≤ 3pp next meeting, ≤ 6pp two meetings out (tolerances to tune).
- Cross-source: futures-implied E[rate] path vs Atlanta Fed MPT mean (mapped to quarters) within ~10bp near term; BoE path vs BoE MPR market-rate conditioning path when published.
- Data quality: overround in [0.95, 1.10]; alert if PM spread > 10c or volume tiny; ZQ stale flag; BoE curve date = previous business day; IADB response is CSV.
- Post-decision: settled Kalshi/Polymarket outcome equals Fed/BoE announced change (outcomes table).

## 8. Licensing rules (must follow)
- Kalshi Developer Agreement §3/§3.1 and Kalshi Data Terms restrict API use/storage/sharing; Polymarket ToS bans scraping and restricts capital-market users; Yahoo is personal-use.
- Therefore: data/ is git-ignored; never commit raw or tidy Kalshi/Polymarket/Yahoo data; publish only code, methodology and aggregated charts/statistics; no public hosted dashboard serving raw PM data unless written permission is obtained. BoE/NY Fed/FRED: attribute sources.

## 9. Open issues / uncertainties (track in GitHub Issues)
1. Kalshi BoE series — unverified; discover or go Polymarket-only.
2. Exact current Kalshi field names (_dollars/_fp) — confirm against live JSON.
3. Polymarket prices-history depth limits — measure and document.
4. ZQ history completeness on Yahoo — measure; no free full history exists (DataMine is paid).
5. BoE OIS xlsx sheet layout and BoE effective-date convention — inspect and encode.
6. Free €STR/other OIS curves — unverified.
7. GitHub Actions limits/behaviour — unverified; local Task Scheduler is the default.
8. Written data-use permission from Kalshi (and Polymarket) for a public research repo — request.
9. NY Fed API official docs and `/last/{N}` cap — confirm; FRED fallback in place.

## 10. Phase 1 live-probe findings (2026-12-07)
- Kalshi `external-api.kalshi.com/trade-api/v2` answers without auth. Price fields are `yes_bid_dollars`, `yes_ask_dollars`, `last_price_dollars` (strings, dollars); size fields end `_fp` (`volume_fp`, `open_interest_fp`, `volume_24h_fp`).
- KXFEDDECISION markets carry `custom_strike` (e.g. `{"Cut": ">25"}`, `{"Hike": "0"}`); this is the primary bucket source. `rules_primary` loses the ">" in some renderings, so it is a fallback only.
- KXFEDDECISION open events (2026-12-07): 26DEC, 27JAN, 27MAR, 27APR, 27JUN, 27JUL, 27SEP, 27OCT, 27DEC, 28JAN. Kalshi has NOT yet updated for the revised Fed calendar: it lists 27OCT (strategy meeting, no decision) and 27DEC (no such meeting) and has no 27NOV event. The pipeline matches by date and logs unmatched events instead of trusting Kalshi's list.
- KXFED ladder markets: `strike_type: "greater"`, `floor_strike` (percent), rules "upper bound ... greater than T%".
- Candlesticks: `yes_bid.close_dollars`, `yes_ask.close_dollars`, `price.previous_dollars`/`price.close_dollars`, `volume_fp`, `open_interest_fp`, `end_period_ts`.
- Polymarket Fed events: title "Fed Decision in <Month>?", slug format varies (`fed-decision-in-december-2026...`, `fed-decision-in-march-2027`). Meeting is identified from the description ("prior to the Federal Reserve's <Month YYYY> meeting"). Outcome labels via `groupItemTitle`: "50+ bps decrease", "25 bps decrease", "No change", "25 bps increase", "50+ bps increase". `bestBid`/`bestAsk`/`lastTradePrice` are numbers (bestBid may be null); `clobTokenIds` is a JSON string. Polymarket resolves on the change in the UPPER bound.
- CLOB `/prices-history?...&fidelity=1440` returns `{"history":[{"t":..,"p":..}]}` with irregular timestamps (not one point per day).
- NY Fed `latest.json` returns `refRates[]` with `type: "EFFR"`, `percentRate`, `targetRateFrom`, `targetRateTo`.
- Yahoo `ZQ{M}{YY}.CBT` daily closes available (ZQZ26 … ZQM27 checked). Yahoo sometimes repeats the previous day's volume.
- From Anthropic's cloud sandbox these hosts are blocked; live runs must happen on Ethen's machine.

## 11. Phase 2 (BoE) implementation notes (2026-12-07)
- Code: fetch/boe_curve.py (zip -> OIS workbook -> short-end forward sheet; header row found by inspection; BoeLayoutError if not recognised), fetch/boe_iadb.py (CSV guard against HTML, Bank Rate change dates, empirical effective lag), derive/ois_path.py, pipeline_boe.py. `python -m rate_odds daily` runs Fed then BoE; one failing does not stop the other.
- VERIFIED 2026-12-08 by `python scripts/probe_boe.py` on Ethen's machine (BoE hosts are blocked from the cloud sandbox):
  - OIS zip contains "OIS daily data current month.xlsx"; sheet "1. fwds, short end". Header row is labelled `months:` (values like 1.00000004, 1–60 months), followed by a `years:` row and a `#VALUE!` row, then dated rows. The parser handles this as is.
  - IADB CSV columns DATE, IUDBEDR, IUDSOIA. Bank Rate can be written as "4"; SONIA is sometimes blank (skipped).
  - Bank Rate changes 2025-12-18 (4.00→3.75) and 2026-11-05 (3.75→4.00) show in IUDBEDR on the announcement day, so effective_lag_days = 0 is confirmed.
  - Polymarket BoE titles: "Bank of England decision in <Month>?" with "decision"/"Decision" in either case (regex is case-insensitive); labels include "No Change"; endDate is 23:59Z on decision day.
  - Kalshi BoE series: KXCBDECISIONENGLAND (per-meeting decision buckets, now `kalshi.series.boe_decision`). Events have no `strike_date`; the decision date comes from markets' `occurrence_datetime`, else the ticker suffix (e.g. -26DEC17). `custom_strike` is {"Action": "Maintain current rate" | "Cut 1-25bps" | "Cut more than 25bps" | "Hike 1-25bps" | "Hike more than 25bps"}; "1-25bps" is valued as a 25bp move. On 2026-12-08 only the Dec-2026 event was open. KXBOE (Bank Rate ladder) had no open events and is not used; BOE is a legacy series.
- BoE quality: the first upcoming MPC meeting's gap always carries a note that the OIS estimate is least reliable. No BoE backfill yet (the archive zip is large; add once the layout is verified).

## 12. Analysis views (2026-12-08)
- Risk premium (derive/premium.py): Piazzesi & Swanson (2008) table as a user-scaled assumption (config `premium`); BoE default 0.5x as a rough proxy.
- Frictions (compare/frictions.py): band = sum_i (half spread + fee) x |value_i - E|. Fees in config `frictions` (Kalshi 0.07·P(1-P); Polymarket Economics 0.05, retrieved 2026-12-08).
- Accuracy (accuracy.py, `python -m rate_odds score`): outcomes from NY Fed target upper bound / IADB Bank Rate; Brier, log score and error at 1/7/30/60 days. meetings.yaml now includes 2026 meetings with status `held` so history can be scored; backfill includes settled Kalshi / closed Polymarket events and keeps PM-only days.
- Lead/lag (leadlag_run.py, `python -m rate_odds leadlag`): hourly paths around events in config/events.yaml (CPI) plus FOMC/MPC decisions; hours-to-half-move per source. Hourly is the finest free resolution; Yahoo intraday only for listed contracts (~730 days). BoE: PM venues only.
- run_daily.ps1 runs `score` and `leadlag --days 10` after `daily`; their failures do not fail the daily task.
