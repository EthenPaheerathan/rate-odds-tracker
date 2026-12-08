"""Map prediction-market outcome descriptions to rate-change buckets (in basis points).

A bucket is (delta_bp_low, delta_bp_high), inclusive, where None means open-ended.
Examples: hold -> (0, 0); cut 25 -> (-25, -25); "cut >25" / "50+ bps decrease" -> (None, -50).
All functions are pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class BucketParseError(ValueError):
    pass


@dataclass(frozen=True)
class Bucket:
    low: int | None   # bp, inclusive; None = open below
    high: int | None  # bp, inclusive; None = open above

    @property
    def is_open(self) -> bool:
        return self.low is None or self.high is None

    def value(self, open_bucket_bp: int = 50) -> float:
        """Representative change in bp. Open-ended buckets take +/- open_bucket_bp
        (configurable; CLAUDE.md 3a uses 50 with a 75 sensitivity run)."""
        if self.low is not None and self.high is not None:
            return (self.low + self.high) / 2
        if self.low is None and self.high is not None:
            return -max(open_bucket_bp, abs(self.high))
        if self.high is None and self.low is not None:
            return max(open_bucket_bp, abs(self.low))
        raise BucketParseError("bucket open on both sides")

    def contains(self, bp: float) -> bool:
        lo_ok = self.low is None or bp >= self.low
        hi_ok = self.high is None or bp <= self.high
        return lo_ok and hi_ok


def _signed(direction: str, size: int) -> int:
    d = direction.lower()
    if d in {"cut", "decrease", "lower", "down"}:
        return -size
    if d in {"hike", "increase", "raise", "up"}:
        return size
    raise BucketParseError(f"unknown direction {direction!r}")


def _bucket_from(direction: str, spec: str) -> Bucket:
    """direction: Cut/Hike. spec: '0', '25', '>25', '50+', '25+'."""
    spec = spec.strip().replace(" ", "")
    m = re.fullmatch(r"(>)?(\d+)(\+)?", spec)
    if not m:
        raise BucketParseError(f"cannot parse size {spec!r}")
    gt, size, plus = m.group(1), int(m.group(2)), m.group(3)
    if size == 0 and not gt:
        return Bucket(0, 0)
    if gt:  # strictly greater than size -> next 25bp step and beyond
        edge = _signed(direction, size + 25)
    elif plus:
        edge = _signed(direction, size)
    else:
        v = _signed(direction, size)
        return Bucket(v, v)
    return Bucket(None, edge) if edge < 0 else Bucket(edge, None)


def kalshi_decision_bucket(custom_strike: dict | None, rules_primary: str | None = None) -> Bucket:
    """KXFEDDECISION market -> bucket.

    Primary source is `custom_strike` (e.g. {"Cut": ">25"}, {"Hike": "0"}), verified live
    2026-12-07. Fallback is the rules_primary text ("... does a Cut of 25bps on ...").
    Titles are never used.
    """
    if custom_strike:
        if len(custom_strike) != 1:
            raise BucketParseError(f"unexpected custom_strike {custom_strike!r}")
        (direction, spec), = custom_strike.items()
        if direction.lower() == "action":
            return _kalshi_action_bucket(str(spec))
        return _bucket_from(direction, str(spec))
    if rules_primary:
        m = re.search(r"does an? (Cut|Hike) of\s*(>?)\s*(\d+)\s*bps", rules_primary, re.I)
        if m:
            return _bucket_from(m.group(1), f"{m.group(2)}{m.group(3)}")
    raise BucketParseError("no custom_strike and unparseable rules_primary")


def _kalshi_action_bucket(text: str) -> Bucket:
    """Kalshi central-bank decision series (e.g. KXCBDECISIONENGLAND, verified live 2026-12-08):
    custom_strike {"Action": "Maintain current rate" | "Cut 1-25bps" | "Cut more than 25bps" | ...}.

    "1-25bps" is valued as a 25bp move: the BoE moves in 25bp steps, so this is the
    same bucket as Fed "Cut 25". "more than 25bps" is open-ended beyond 25.
    """
    t = text.strip()
    if re.fullmatch(r"(maintain(\s+current\s+rate)?|hold|no\s+change|unchanged)", t, re.I):
        return Bucket(0, 0)
    m = re.fullmatch(r"(cut|hike|raise|lower)\s+more\s+than\s+(\d+)\s*bps?", t, re.I)
    if m:
        return _bucket_from(m.group(1), f">{m.group(2)}")
    m = re.fullmatch(r"(cut|hike|raise|lower)\s+(?:(\d+)\s*-\s*)?(\d+)\s*bps?", t, re.I)
    if m:
        lo, hi = int(m.group(2) or m.group(3)), int(m.group(3))
        if hi % 25 or (lo > 1 and lo != hi):
            raise BucketParseError(f"unexpected Kalshi action range {text!r}")
        return _bucket_from(m.group(1), str(hi))
    raise BucketParseError(f"cannot parse Kalshi action {text!r}")


_PM_LABEL = re.compile(r"^\s*(\d+)\s*(\+)?\s*bps?\s+(decrease|increase|cut|hike)\s*$", re.I)


def polymarket_label_bucket(label: str) -> Bucket:
    """Polymarket groupItemTitle -> bucket. e.g. 'No change', '25 bps decrease', '50+ bps increase'."""
    text = label.strip()
    if re.fullmatch(r"no\s+change|hold|unchanged|pause", text, re.I):
        return Bucket(0, 0)
    m = _PM_LABEL.match(text)
    if not m:
        raise BucketParseError(f"cannot parse Polymarket label {label!r}")
    size, plus, direction = int(m.group(1)), m.group(2), m.group(3)
    return _bucket_from(direction, f"{size}{'+' if plus else ''}")


def bucket_for_value(buckets: list[Bucket], bp: float) -> int | None:
    """Index of the bucket that contains a change of `bp`, or None."""
    for i, b in enumerate(buckets):
        if b.contains(bp):
            return i
    return None
