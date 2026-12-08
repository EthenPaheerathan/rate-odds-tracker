"""Bank Rate (IUDBEDR) and SONIA (IUDSOIA) from the BoE IADB CSV endpoint.

The endpoint can answer HTTP 200 with an HTML error page, so the body is checked before parsing.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime

from rate_odds.fetch.http import HttpClient


class IadbError(RuntimeError):
    pass


@dataclass(frozen=True)
class BoeRateObs:
    date: date
    bank_rate: float | None
    sonia: float | None


def _d(s: str) -> date:
    s = s.strip()
    for fmt in ("%d %b %Y", "%d/%b/%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise IadbError(f"unrecognised IADB date {s!r}")


def parse_iadb_csv(text: str) -> list[BoeRateObs]:
    head = text.lstrip()[:200].lower()
    if head.startswith("<") or "<html" in head:
        raise IadbError("IADB returned HTML, not CSV (error page with HTTP 200?)")
    reader = csv.DictReader(io.StringIO(text.strip()))
    if not reader.fieldnames or "DATE" not in [f.strip().upper() for f in reader.fieldnames]:
        raise IadbError(f"IADB CSV has no DATE column: {reader.fieldnames}")
    out = []
    for row in reader:
        r = {k.strip().upper(): (v or "").strip() for k, v in row.items() if k}
        if not r.get("DATE"):
            continue
        out.append(BoeRateObs(_d(r["DATE"]),
                              float(r["IUDBEDR"]) if r.get("IUDBEDR") else None,
                              float(r["IUDSOIA"]) if r.get("IUDSOIA") else None))
    if not out:
        raise IadbError("IADB CSV parsed but had no rows")
    return sorted(out, key=lambda o: o.date)


def fetch_iadb(http: HttpClient, url_template: str, date_from: date) -> str:
    url = url_template.format(date_from=date_from.strftime("%d/%b/%Y"))
    return http.get(url).text


def bank_rate_changes(obs: list[BoeRateObs]) -> list[tuple[date, float, float]]:
    """(first date at new rate, old, new) for every change in IUDBEDR."""
    out, prev = [], None
    for o in obs:
        if o.bank_rate is None:
            continue
        if prev is not None and abs(o.bank_rate - prev) > 1e-9:
            out.append((o.date, prev, o.bank_rate))
        prev = o.bank_rate
    return out


def infer_effective_lag(obs: list[BoeRateObs], decision_dates: list[date]) -> dict[date, int]:
    """For each decision date followed by a Bank Rate change within 10 days, the number of
    calendar days between the decision and the first date IUDBEDR shows the new rate.
    Used to verify the BoE effective-date rule empirically (CLAUDE.md 2)."""
    changes = bank_rate_changes(obs)
    out = {}
    for d in decision_dates:
        hits = [c for c in changes if 0 <= (c[0] - d).days <= 10]
        if hits:
            out[d] = (hits[0][0] - d).days
    return out
