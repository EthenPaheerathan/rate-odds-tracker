# rate-odds-tracker

Measures where, and by how much, prediction markets (Kalshi, Polymarket) **disagree** with
interest-rate markets (30-day fed funds futures; BoE OIS later) about upcoming central-bank
decisions, and tracks that gap daily.

This is a measurement and analysis tool only. It places no orders, uses no authenticated
endpoints and produces no signals. Free, public data only.

**Status:** Fed and Bank of England pipelines, a dashboard, and four analysis views: risk premium,
frictions, accuracy after each decision, and reactions to news. See `CLAUDE.md` for the full
specification.

## Setup (Windows, PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev,app]"
copy .env.example .env   # optional: FRED_API_KEY for the fallback
```

## Use

```powershell
python scripts\probe_live.py                 # check the live Fed-side APIs still look as expected
python scripts\probe_boe.py                  # same for the Bank of England sources
python -m rate_odds daily                    # today's rows for every upcoming Fed and BoE meeting
python -m rate_odds backfill --start 2026-09-01
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1   # daily 22:30, runs if missed
streamlit run app\streamlit_app.py           # dashboard in your browser (Ctrl+C to stop)
python scripts\check_fedwatch.py            # compare our Fed odds with CME FedWatch (see below)
python -m rate_odds score                    # score every source after each decision (see Analysis)
python -m rate_odds leadlag --days 30        # hourly reactions to recent CPI / FOMC / MPC events
pytest
```

If PowerShell refuses to run `Activate.ps1`, run this once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### Low-confidence gaps
Every gap is stored with `quality` = `ok` or `low` (with a reason in `quality_notes`). "Low" means
the prediction-market prices behind it are thin or stale, for example the far-out Kalshi rate
ladder whose prices are out of order. The dashboard hides those by default; the terminal summary
marks them with `?`. Thresholds are in `config/sources.yaml` under `quality`.

Output goes to `data/rate_odds.sqlite` (tables `rates_implied`, `pm_dist`, `gaps`, ...) and raw
responses to `data/raw/YYYY-MM-DD/`. `data/` is git-ignored and must never be committed:
Kalshi, Polymarket and Yahoo data are under licence terms that forbid redistribution.

## What is measured (Fed)

- **Futures side:** CME FedWatch method applied to ZQ closes: implied month averages
  `100 - P`, walked forward meeting by meeting from the current EFFR, then split into the two
  nearest 25bp outcomes.
- **Prediction-market side:** per-meeting bucket prices (mid if the spread is at most 10c, else
  last trade), normalised for overround; expected change with open-ended buckets at +/-50bp
  (75bp sensitivity).
- **Gap:** `gap_bp = E_PM[change] - E_futures[change]`, plus a probability gap on the "move"
  bucket, PM tail mass, and Kalshi minus Polymarket.

Sources: Federal Reserve Bank of New York (EFFR), Federal Reserve Board (FOMC calendar),
Kalshi and Polymarket public market data, Yahoo Finance (ZQ, personal use).

## What is measured (Bank of England)

- **Rates side:** the BoE's daily OIS instantaneous forward curve, converted to an overnight rate,
  averaged over the days between one MPC meeting and the next, minus the usual SONIA-Bank Rate
  spread. That gives an expected Bank Rate after each meeting and the expected change at each one.
- **Prediction-market side:** Polymarket's "Bank of England decision in <Month>?" buckets and Kalshi's
  BoE decision series (KXCBDECISIONENGLAND).
- Caveat: the OIS curve is smoothed and dated the previous business day, so the nearest meeting is
  the least reliable estimate.

## Checking the Fed numbers against CME FedWatch

CME's FedWatch tool uses the same method on the same futures, so it is the natural cross-check.
It is checked by hand only (no scraping).

1. Run `python -m rate_odds daily` in the evening, after US markets close.
2. Open https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html. For the next
   meeting and the one after, copy each target range and its probability into
   `tests/manual_fedwatch.csv`, one line each (the file has an example at the top).
3. Run `python scripts\check_fedwatch.py`. It prints PASS or FAIL per meeting.

A match counts as OK when every range is within **3 percentage points** for the next meeting and
**6pp** for the one after, and the expected upper bound is within **3bp**. Later meetings are shown
for information only. Small differences are normal: CME uses its own settlement prices and
EFFR assumptions, while we use Yahoo's closing prices, which can be delayed or stale.

## Analysis

The gap on its own says two markets disagree. The four views below ask *why* they might, and which
one has been right. Each has a tab in the dashboard.

### 1. Risk premium: how much of the gap is not disagreement at all?

Futures and OIS prices are not pure forecasts. Someone holding a fed funds future is exposed to rate
risk and wants paying for it, so on average the futures-implied rate has sat **above** the rate that
was later set. Piazzesi & Swanson (2008) put that average excess return at about 3, 6, 11, 16, 23
and 31bp for contracts 1 to 6 months ahead (1988-2005). A prediction-market contract is a bet on
the decision itself and carries no such hedging premium in principle.

So for each meeting the tracker takes an assumed premium out of the rates-market expectation:

- premium on the rate level h months ahead: `pi(h)`, interpolated from the table above;
- the part belonging to meeting k: `pi(h_k) - pi(h_{k-1})`, where h is months to the effective date;
- adjusted rates expectation = rates expectation − that part; adjusted gap = PM − adjusted rates.

It then reports the **share of the gap the premium could explain**. The premium is not constant: it
is larger when uncertainty is high and was close to zero at the zero lower bound. The dashboard
therefore treats it as a scale from 0 to 1.5 times the historical average. For the BoE there is no
matching OIS study, so the default is half the Fed table, which is a rough proxy. Once decisions are
scored (below), the average error of the rates-market expectation by horizon gives a direct, if
noisy, estimate of the premium in this sample.

### 2. Frictions: is the gap bigger than the cost of moving the price?

A quoted probability is only pinned down to within half the bid-ask spread plus the trading fee:
nobody can usefully push a price that sits inside that band. For each outcome bucket the cost is
`c = half spread + fee`, with fees as published:

- **Kalshi:** `0.07 × P × (1 − P)` per $1 contract, rounded up to the cent per order (general schedule).
- **Polymarket:** taker fee `rate × P × (1 − P)`. The rate is 0.05 for Economics and 0.04 for Finance
  at retrieval. Makers pay no fee.

Moving probability between buckets within those bands shifts the expected change by about
`Σ c_i × |value_i − E|`. That is the **friction band**. A gap inside it is consistent with frictions
alone. Other frictions are not in the band but help gaps persist:

- position limits and accountability levels;
- capital locked up until the meeting;
- deposit and withdrawal costs;
- the fact that the people who trade rates futures and the people allowed on each prediction market
  are largely different groups.

Fee rates live in `config/sources.yaml` (`frictions`) with their retrieval date. Check them before
relying on old results.

### 3. Accuracy: who has been right?

After each decision the actual change is read from official data: the upper bound of the Fed target
range (NY Fed) and Bank Rate (BoE IADB). Each source's forecast from 1, 7, 30 and 60 days before is
then scored:

- the probability it put on what happened;
- the **Brier score**, `Σ (p_i − 1[i = actual])²`, where 0 is perfect;
- the **log score**, `log p_actual`;
- the error of its expected change.

Diercks, Katz & Wright (2026, FEDS 2026-010) run this kind of comparison over a longer sample. Here
it builds up meeting by meeting. Read early numbers as illustrative: a handful of meetings cannot
separate sources statistically. The rates-market probabilities use the two-outcome split, so they
can put 0% on a surprise, which the Brier score punishes hard.

Scores need snapshots from before a decision. The daily task stores them. `python -m rate_odds
backfill --start 2026-06-01` also rebuilds past Fed meetings from settled Kalshi and closed
Polymarket markets. Yahoo usually drops expired futures contracts, so older days may have
prediction-market scores but no rates-market score. BoE scores start from the daily runs.

### 4. News reactions: which market moves first?

For each US CPI release (BLS schedule), each FOMC and MPC decision, and any speech added to
`config/events.yaml`, the tracker rebuilds each source's expected change for the next two meetings
**hour by hour**, from 6 hours before to 24 hours after. It records the move across the event and
the **hours each source took to make half of it**. The difference is the lead: positive means the
rates market got there first.

Hourly bars are the finest history that all three sources give for free:

- Kalshi candlesticks at 60 minutes;
- Polymarket `prices-history` with fidelity 60;
- Yahoo 60-minute ZQ bars.

As a result, a lead of under an hour shows as "same hour". Yahoo keeps intraday bars for about two
years and only for contracts it still lists. The daily task therefore runs `leadlag --days 10`
after each run, which stores each event's paths while the data are still there. The BoE has no free
intraday rates series, so BoE events compare Kalshi with Polymarket only.

### Limitations (all views)

- **Two-outcome split:** the rates-market probabilities split each expected change into the two
  nearest 25bp outcomes.
- **Premia** are assumed, not observed.
- **Smoothing:** the BoE curve is smoothed and dated the previous business day.
- **Thin prediction markets:** prices can rest on last trades, and overround is normalised away.
- **Timing:** prediction-market prices are taken at the daily run, while futures closes come from
  Yahoo.
- **Licensing:** prediction-market and Yahoo data cannot be redistributed, so only code, method and
  aggregated statistics or charts are published.

### References

- Piazzesi, M. & Swanson, E. (2008), "Futures prices as risk-adjusted forecasts of monetary
  policy", *Journal of Monetary Economics* 55(4) (NBER w10547).
- Diercks, A., Katz, J. & Wright, J. (2026), FEDS 2026-010, Federal Reserve Board.
- Kalshi fee schedule (kalshi.com/docs/kalshi-fee-schedule.pdf); Polymarket fees
  (docs.polymarket.com/trading/fees); BLS CPI release schedule
  (bls.gov/schedule/news_release/cpi.htm).
- Prior work: rxj0102/prediction-market-pricing-gap, bkchou/mosi, cme-fedwatch.
