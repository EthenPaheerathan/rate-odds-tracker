"""NY Fed reference rates (no key). EFFR level and target range."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from rate_odds.fetch.http import HttpClient


@dataclass(frozen=True)
class EffrObs:
    date: date
    effr: float
    target_low: float
    target_high: float


def parse_effr(payload: dict) -> list[EffrObs]:
    out = []
    for r in payload.get("refRates", []):
        if r.get("type") != "EFFR":
            continue
        out.append(EffrObs(date.fromisoformat(r["effectiveDate"]), float(r["percentRate"]),
                           float(r["targetRateFrom"]), float(r["targetRateTo"])))
    return sorted(out, key=lambda o: o.date)


@dataclass
class NyFedClient:
    http: HttpClient
    latest_url: str
    effr_search_url: str

    def latest(self) -> dict:
        return self.http.get_json(self.latest_url)

    def effr_history(self, start: date, end: date) -> dict:
        return self.http.get_json(self.effr_search_url, {
            "startdate": start.strftime("%m/%d/%Y"), "enddate": end.strftime("%m/%d/%Y")})
