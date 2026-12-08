# rate-odds-tracker

Measures where, and by how much, prediction markets (Kalshi, Polymarket) **disagree** with
interest-rate markets (30-day fed funds futures; BoE OIS later) about upcoming central-bank
decisions, and tracks that gap daily.

This is a measurement and analysis tool only. It places no orders, uses no authenticated
endpoints and produces no signals. Free, public data only.

**Status:** Fed (Phase 1) and Bank of England (Phase 2) pipelines, plus the dashboard (Phase 3). Full method and findings come in Phase 4; see `CLAUDE.md`
for the specification.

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
- **Prediction-market side:** Polymarket's "Bank of England decision in <Month>?" buckets (Kalshi
  too, if a BoE series turns up).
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
