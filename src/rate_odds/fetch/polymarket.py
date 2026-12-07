"""Polymarket public market data via Gamma + CLOB (no auth). Read-only."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from rate_odds.fetch.http import HttpClient, to_float


def token_ids(market: dict) -> tuple[str | None, str | None]:
    """clobTokenIds is a JSON string '[YES, NO]'."""
    raw = market.get("clobTokenIds")
    if not raw:
        return None, None
    ids = json.loads(raw) if isinstance(raw, str) else raw
    return (ids[0] if ids else None, ids[1] if len(ids) > 1 else None)


def market_prices(m: dict) -> dict:
    return {
        "yes_bid": to_float(m.get("bestBid")),
        "yes_ask": to_float(m.get("bestAsk")),
        "last": to_float(m.get("lastTradePrice")),
        "volume": to_float(m.get("volumeNum", m.get("volume"))),
        "open_interest": None,
    }


def event_meeting_month(event: dict, meeting_regex: str) -> tuple[int, int] | None:
    """'... prior to the Federal Reserve's January 2027 meeting' -> (2027, 1)."""
    m = re.search(meeting_regex, event.get("description") or "")
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%B %Y")
    return dt.year, dt.month


@dataclass
class PolymarketClient:
    http: HttpClient
    gamma_url: str
    clob_url: str

    def search_events(self, query: str, active_only: bool = True) -> list[dict]:
        params = {"q": query, "limit_per_type": 50}
        if active_only:
            params["events_status"] = "active"
        return self.http.get_json(f"{self.gamma_url}/public-search", params).get("events", []) or []

    def event_by_slug(self, slug: str) -> dict:
        return self.http.get_json(f"{self.gamma_url}/events/slug/{slug}")

    def prices_history(self, token_id: str, start_ts: int, end_ts: int, fidelity: int = 1440) -> list[dict]:
        data = self.http.get_json(
            f"{self.clob_url}/prices-history",
            {"market": token_id, "startTs": start_ts, "endTs": end_ts, "fidelity": fidelity},
        )
        return data.get("history", []) or []

    def prices_history_chunked(self, token_id: str, start_ts: int, end_ts: int,
                               chunk_days: int = 14, fidelity: int = 1440) -> list[dict]:
        """Long ranges can silently truncate; request explicit windows and de-duplicate."""
        out: dict[int, float] = {}
        step = chunk_days * 86400
        t = start_ts
        while t < end_ts:
            for pt in self.prices_history(token_id, t, min(t + step, end_ts), fidelity):
                out[int(pt["t"])] = float(pt["p"])
            t += step
        return [{"t": k, "p": out[k]} for k in sorted(out)]
