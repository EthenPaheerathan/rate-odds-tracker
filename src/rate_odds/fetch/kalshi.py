"""Kalshi public market data (no auth). Read-only. CLAUDE.md section 1 / 10."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from rate_odds.fetch.http import HttpClient, first_present, to_float


def _cents_to_dollars(v: Any) -> float | None:
    f = to_float(v)
    return None if f is None else f / 100.0


def market_prices(m: dict) -> dict[str, float | None]:
    """Parse bid/ask/last/volume/OI from a market dict, new *_dollars/*_fp names first,
    legacy integer-cent names as fallback."""
    bid = to_float(first_present(m, "yes_bid_dollars"))
    if bid is None:
        bid = _cents_to_dollars(first_present(m, "yes_bid"))
    ask = to_float(first_present(m, "yes_ask_dollars"))
    if ask is None:
        ask = _cents_to_dollars(first_present(m, "yes_ask"))
    last = to_float(first_present(m, "last_price_dollars"))
    if last is None:
        last = _cents_to_dollars(first_present(m, "last_price"))
    volume = to_float(first_present(m, "volume_fp", "volume"))
    oi = to_float(first_present(m, "open_interest_fp", "open_interest"))
    # Kalshi shows an empty book side as bid 0 / ask 1; treat those as missing.
    if bid is not None and bid <= 0:
        bid = None
    if ask is not None and ask >= 1:
        ask = None
    return {"yes_bid": bid, "yes_ask": ask, "last": last, "volume": volume, "open_interest": oi}


_TICKER_DATE = re.compile(r"-(\d{2})([A-Z]{3})(\d{2})$")
_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}


def _iso_date(s: str) -> date:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).date()


def event_decision_date(event: dict) -> date | None:
    """Decision date of a Kalshi event.

    KXFEDDECISION events carry `strike_date`. KXCBDECISIONENGLAND events (verified live
    2026-12-08) do not: their markets carry `occurrence_datetime`, and the event ticker ends
    in YYMONDD (e.g. KXCBDECISIONENGLAND-26DEC17). Tried in that order.
    """
    if event.get("strike_date"):
        return _iso_date(event["strike_date"])
    for mk in event.get("markets") or []:
        if mk.get("occurrence_datetime"):
            return _iso_date(mk["occurrence_datetime"])
    m = _TICKER_DATE.search(event.get("event_ticker", ""))
    if m and m.group(2) in _MONTHS:
        return date(2000 + int(m.group(1)), _MONTHS[m.group(2)], int(m.group(3)))
    return None


@dataclass
class KalshiClient:
    http: HttpClient
    base_url: str

    def events(self, series_ticker: str, status: str = "open", nested: bool = True) -> list[dict]:
        out: list[dict] = []
        cursor = None
        while True:
            params = {"series_ticker": series_ticker, "status": status, "limit": 200,
                      "with_nested_markets": str(nested).lower()}
            if cursor:
                params["cursor"] = cursor
            data = self.http.get_json(f"{self.base_url}/events", params)
            out.extend(data.get("events", []))
            cursor = data.get("cursor")
            if not cursor:
                return out

    def market(self, ticker: str) -> dict:
        return self.http.get_json(f"{self.base_url}/markets/{ticker}").get("market", {})

    def candlesticks(self, series: str, ticker: str, start_ts: int, end_ts: int, period: int = 1440) -> list[dict]:
        data = self.http.get_json(
            f"{self.base_url}/series/{series}/markets/{ticker}/candlesticks",
            {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period},
        )
        return data.get("candlesticks", [])

    def historical_cutoff(self) -> dict:
        return self.http.get_json(f"{self.base_url}/historical/cutoff")

    def historical_candlesticks(self, ticker: str, start_ts: int, end_ts: int, period: int = 1440) -> list[dict]:
        data = self.http.get_json(
            f"{self.base_url}/historical/markets/{ticker}/candlesticks",
            {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period},
        )
        return data.get("candlesticks", [])


def candle_prices(c: dict) -> dict[str, Any]:
    """Close-of-period bid/ask/last from a candlestick (dollar fields, cent fallback)."""
    def side(name: str) -> float | None:
        s = c.get(name) or {}
        v = to_float(s.get("close_dollars"))
        return v if v is not None else _cents_to_dollars(s.get("close"))
    price = c.get("price") or {}
    last = to_float(first_present(price, "close_dollars", "previous_dollars"))
    if last is None:
        last = _cents_to_dollars(first_present(price, "close", "previous"))
    bid, ask = side("yes_bid"), side("yes_ask")
    if bid is not None and bid <= 0:
        bid = None
    if ask is not None and ask >= 1:
        ask = None
    return {
        "end_ts": int(c["end_period_ts"]),
        "yes_bid": bid, "yes_ask": ask, "last": last,
        "volume": to_float(first_present(c, "volume_fp", "volume")),
        "open_interest": to_float(first_present(c, "open_interest_fp", "open_interest")),
    }
