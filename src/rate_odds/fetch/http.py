"""Shared HTTP client: throttled, retries with exponential backoff on 429/5xx, raw dumps.

Read-only GETs against public endpoints. No authentication, no order endpoints.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import date
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger(__name__)


class Throttle:
    def __init__(self, max_per_s: float):
        self.min_interval = 1.0 / max_per_s if max_per_s > 0 else 0.0
        self._last = 0.0

    def wait(self) -> None:
        delta = time.monotonic() - self._last
        if delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last = time.monotonic()


class HttpClient:
    def __init__(self, max_per_s: float, user_agent: str, timeout_s: float = 30,
                 max_retries: int = 5, backoff_base_s: float = 1.0, session: requests.Session | None = None):
        self.throttle = Throttle(max_per_s)
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept": "application/json"})

    def get(self, url: str, params: dict | None = None) -> requests.Response:
        for attempt in range(self.max_retries + 1):
            self.throttle.wait()
            resp = self.session.get(url, params=params, timeout=self.timeout_s)
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == self.max_retries:
                    resp.raise_for_status()
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else self.backoff_base_s * 2 ** attempt
                log.warning("HTTP %s from %s; retry in %.1fs", resp.status_code, url, delay)
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError("unreachable")

    def get_json(self, url: str, params: dict | None = None) -> Any:
        return self.get(url, params).json()


def raw_dir(base: Path, asof: date) -> Path:
    d = base / asof.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def dump_json(base: Path, asof: date, name: str, payload: Any) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    path = raw_dir(base, asof) / f"{safe}.json"
    path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return path


def to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def first_present(d: dict, *keys: str) -> Any:
    """Defensive field access across old/new API field names."""
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None
