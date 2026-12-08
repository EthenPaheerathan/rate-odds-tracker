"""Central-bank meeting calendars from config/meetings.yaml."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import yaml

from rate_odds.config import CONFIG_DIR

DECISION_STATUSES = {"tentative", "confirmed", "held"}


@dataclass(frozen=True)
class Meeting:
    cb: str
    decision_date: date
    status: str
    source_url: str
    retrieved_on: str
    effective_lag_days: int = 1

    @property
    def meeting_id(self) -> str:
        return f"{self.cb.upper()}-{self.decision_date.isoformat()}"

    @property
    def has_decision(self) -> bool:
        return self.status in DECISION_STATUSES

    @property
    def effective_date(self) -> date:
        # Fed: decision + 1 day. BoE: from meetings.yaml effective_lag_days (checked against IADB
        # by pipeline_boe, which warns if the data disagrees).
        return self.decision_date + timedelta(days=self.effective_lag_days)


def load_meetings(cb: str, path: Path | None = None) -> list[Meeting]:
    path = path or CONFIG_DIR / "meetings.yaml"
    with path.open(encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)[cb]
    out = [
        Meeting(
            cb=cb,
            decision_date=date.fromisoformat(m["decision_date"]),
            status=m["status"],
            source_url=cfg["source_url"],
            retrieved_on=str(cfg["retrieved_on"]),
            effective_lag_days=int(cfg.get("effective_lag_days", 1)),
        )
        for m in cfg["meetings"]
    ]
    return sorted(out, key=lambda m: m.decision_date)


def upcoming_decisions(meetings: list[Meeting], asof: date) -> list[Meeting]:
    """Meetings with a policy decision whose decision date is on or after `asof`."""
    return [m for m in meetings if m.has_decision and m.decision_date >= asof]


def meeting_by_date(meetings: list[Meeting], d: date) -> Meeting | None:
    for m in meetings:
        if m.decision_date == d:
            return m
    return None


def meeting_by_month(meetings: list[Meeting], year: int, month: int) -> Meeting | None:
    hits = [m for m in meetings if m.has_decision and (m.decision_date.year, m.decision_date.month) == (year, month)]
    return hits[0] if len(hits) == 1 else None
