# rate-odds-tracker

Measures where, and by how much, prediction markets (Kalshi, Polymarket) **disagree** with
interest-rate markets (30-day fed funds futures; BoE OIS later) about upcoming central-bank
decisions, and tracks that gap daily.

This is a measurement and analysis tool only. It places no orders, uses no authenticated
endpoints and produces no signals. Free, public data only.

**Status:** Phase 1 (Fed) in progress. Full method and findings come in Phase 4; see `CLAUDE.md`
for the specification.

## Setup (Windows, PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # optional: FRED_API_KEY for the fallback
```

## Use

```powershell
python scripts\probe_live.py                 # check the live APIs still look as expected
python -m rate_odds daily                    # today's rows for every upcoming FOMC meeting
python -m rate_odds backfill --start 2026-09-01
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1   # daily 22:30, runs if missed
pytest
```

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
