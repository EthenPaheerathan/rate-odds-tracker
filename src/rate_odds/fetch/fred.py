"""FRED fallback (free key in .env as FRED_API_KEY)."""

from __future__ import annotations

import os
from datetime import date

from rate_odds.fetch.http import HttpClient


def fred_series(http: HttpClient, url: str, series_id: str, start: date, api_key_env: str = "FRED_API_KEY") -> list[tuple[date, float]]:
    key = os.environ.get(api_key_env)
    if not key:
        raise RuntimeError(f"{api_key_env} not set; add it to .env to use the FRED fallback")
    data = http.get_json(url, {"series_id": series_id, "api_key": key, "file_type": "json",
                               "observation_start": start.isoformat()})
    out = []
    for o in data.get("observations", []):
        if o.get("value") not in (None, "", "."):
            out.append((date.fromisoformat(o["date"]), float(o["value"])))
    return out
