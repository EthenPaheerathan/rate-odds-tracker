# Test fixtures

- `nyfed_effr_search.json`: real NY Fed response (public data, attribute: Federal Reserve Bank of New York).
- `kalshi_fed_events.json`, `polymarket_fed_events.json`: **synthetic** payloads. Field names and
  structure copy the live APIs as probed on 2026-12-07 (see CLAUDE.md section 10), but every price,
  volume and id is made up. Real Kalshi / Polymarket data is never committed (CLAUDE.md section 8).
- ZQ prices used in tests are illustrative round numbers, not Yahoo data.
- `boe_ois_synthetic.zip`, `boe_iadb_synthetic.csv`, `polymarket_boe_events.json`: **synthetic**.
  The OIS workbook copies the layout we expect from the BoE file (unverified until
  `scripts/probe_boe.py` is run); all numbers are made up.
