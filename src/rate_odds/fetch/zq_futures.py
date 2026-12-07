"""30-day fed funds futures (ZQ) daily closes via yfinance. Yahoo data is personal-use only:
it stays in data/ (git-ignored) and is never committed."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ZqBar:
    ticker: str
    date: date
    close: float
    volume: float | None
    stale: bool


def flag_stale(rows: list[tuple[date, float, float | None]]) -> list[bool]:
    """Stale = zero volume and price unchanged from the previous row (CLAUDE.md 1)."""
    flags = []
    prev = None
    for _, close, vol in rows:
        flags.append(prev is not None and (vol or 0) == 0 and abs(close - prev) < 1e-9)
        prev = close
    return flags


def fetch_history(ticker: str, period: str = "max") -> list[ZqBar]:
    import yfinance as yf  # imported lazily so unit tests never touch the network

    # yfinance logs a scary ERROR for contracts Yahoo doesn't list yet (e.g. ZQH28); we handle it.
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    df = yf.Ticker(ticker).history(period=period, interval="1d", auto_adjust=False)
    if df is None or df.empty:
        log.warning("yfinance returned no rows for %s", ticker)
        return []
    rows = [(idx.date(), float(r["Close"]), float(r["Volume"]) if r["Volume"] == r["Volume"] else None)
            for idx, r in df.iterrows()]
    stale = flag_stale(rows)
    return [ZqBar(ticker, d, c, v, s) for (d, c, v), s in zip(rows, stale)]
