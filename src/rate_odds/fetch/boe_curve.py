"""Bank of England OIS instantaneous forward curve: zip -> xlsx -> tidy rows.

The BoE publishes zips of xlsx workbooks. We pick the OIS workbook, then the short-end forward
sheet, and locate the maturity header row by inspection instead of hard-coding row numbers.
If the layout is not recognised we raise BoeLayoutError with what we saw (CLAUDE.md 1: fail loudly).

Layout assumptions (UNVERIFIED until scripts/probe_boe.py is run on the live file):
- workbook name contains "OIS"; sheet name contains "fwd"/"forward" and "short"
- one header row: label cell (e.g. "months:" / "years:") then increasing numeric maturities
- below it, one row per business day: a date in the first column, then rates in percent
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

from rate_odds.fetch.http import HttpClient


class BoeLayoutError(RuntimeError):
    pass


@dataclass(frozen=True)
class ForwardCurve:
    curve_date: date
    maturities_months: list[float]
    rates_pct: list[float]          # instantaneous forwards, continuously compounded, percent
    source: str                     # "<workbook> / <sheet>"


def pick_ois_workbook(names: list[str]) -> str:
    xl = [n for n in names if n.lower().endswith((".xlsx", ".xls")) and "ois" in n.lower()]
    if not xl:
        raise BoeLayoutError(f"no OIS workbook in zip; files: {names}")
    # prefer the current-month file if several are present
    xl.sort(key=lambda n: ("current" not in n.lower(), n))
    return xl[0]


def pick_forward_sheet(sheet_names: list[str]) -> str:
    def norm(s: str) -> str:
        return s.lower().replace(" ", "")
    hits = [s for s in sheet_names if ("fwd" in norm(s) or "forward" in norm(s)) and "short" in norm(s)]
    if len(hits) != 1:
        raise BoeLayoutError(f"expected one short-end forward sheet, found {hits}; sheets: {sheet_names}")
    return hits[0]


def _num(v) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _as_date(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        for fmt in ("%d %b %Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%y"):
            try:
                return datetime.strptime(v.strip(), fmt).date()
            except ValueError:
                pass
    return None


def parse_forward_rows(rows: list[tuple], source: str = "") -> list[ForwardCurve]:
    """rows: sheet values as tuples (openpyxl iter_rows(values_only=True))."""
    header_i, mats, unit = None, None, "months"
    for i, row in enumerate(rows[:40]):
        nums = [_num(v) for v in row[1:]]
        vals = [x for x in nums if x is not None]
        if len(vals) >= 5 and all(b > a for a, b in zip(vals, vals[1:])) and _as_date(row[0]) is None:
            header_i, mats = i, vals
            label = str(row[0] or "").lower()
            unit = "years" if "year" in label else "months"
            break
    if header_i is None or mats is None:
        raise BoeLayoutError(f"{source}: no maturity header row in the first 40 rows; first rows: {rows[:6]}")
    if unit == "years":
        mats = [m * 12 for m in mats]
    out = []
    for row in rows[header_i + 1:]:
        d = _as_date(row[0]) if row else None
        if d is None:
            continue
        vals = [_num(v) for v in row[1:1 + len(mats)]]
        pairs = [(m, v) for m, v in zip(mats, vals) if v is not None]
        if len(pairs) >= 3:
            out.append(ForwardCurve(d, [p[0] for p in pairs], [p[1] for p in pairs], source))
    if not out:
        raise BoeLayoutError(f"{source}: header found at row {header_i + 1} but no dated rows below it")
    return out


def parse_zip(content: bytes) -> list[ForwardCurve]:
    from openpyxl import load_workbook

    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = pick_ois_workbook(zf.namelist())
        wb = load_workbook(io.BytesIO(zf.read(name)), read_only=True, data_only=True)
    sheet = pick_forward_sheet(wb.sheetnames)
    rows = [tuple(r) for r in wb[sheet].iter_rows(values_only=True)]
    return parse_forward_rows(rows, f"{name} / {sheet}")


def describe_zip(content: bytes) -> str:
    """Human-readable layout dump for scripts/probe_boe.py."""
    from openpyxl import load_workbook

    lines = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        lines.append(f"zip files: {zf.namelist()}")
        for n in zf.namelist():
            if not re.search(r"\.xlsx?$", n, re.I):
                continue
            wb = load_workbook(io.BytesIO(zf.read(n)), read_only=True, data_only=True)
            lines.append(f"\n== {n}: sheets {wb.sheetnames}")
            for s in wb.sheetnames:
                rows = [tuple(r)[:8] for r, _ in zip(wb[s].iter_rows(values_only=True), range(8))]
                lines.append(f"  -- {s}")
                lines.extend(f"     {r}" for r in rows)
    return "\n".join(lines)


def fetch_zip(http: HttpClient, url: str) -> bytes:
    resp = http.get(url)
    if not resp.content.startswith(b"PK"):
        raise BoeLayoutError(f"{url} did not return a zip (got {resp.headers.get('Content-Type')})")
    return resp.content
