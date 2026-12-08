from datetime import date, datetime, timezone

import pytest

from rate_odds.calendars import load_meetings
from rate_odds.derive.buckets import Bucket
from rate_odds.leadlag_run import Event, build_events, futures_paths, hour_grid, meetings_after, pm_path

H = 3600


def test_build_events_times():
    evs = build_events({"cpi": {"tz": "America/New_York", "time": "08:30", "dates": ["2026-12-10"]}},
                       load_meetings("fed"), load_meetings("boe"))
    cpi = [e for e in evs if e.event_type == "cpi"][0]
    assert datetime.fromtimestamp(cpi.ts, tz=timezone.utc) == datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc)
    fomc = [e for e in evs if e.event_id == "FOMC-2026-12-09"][0]
    assert datetime.fromtimestamp(fomc.ts, tz=timezone.utc).hour == 19          # 14:00 ET
    mpc = [e for e in evs if e.event_id == "MPC-2026-12-17"][0]
    assert datetime.fromtimestamp(mpc.ts, tz=timezone.utc).hour == 12          # 12:00 London (GMT)
    assert not any(e.event_id == "FOMC-2027-10-27" for e in evs)              # no-decision meeting


def test_meetings_after_excludes_own_meeting():
    fed = load_meetings("fed")
    ev = Event("FOMC-2026-12-09", "fomc", "fed", int(datetime(2026, 12, 9, 19, tzinfo=timezone.utc).timestamp()), "")
    ms = meetings_after(ev, fed, 2)
    assert [m.decision_date for m in ms] == [date(2027, 1, 27), date(2027, 3, 17)]


def test_futures_paths_reacts_to_price_jump():
    fed = load_meetings("fed")
    jan = [m for m in fed if m.decision_date == date(2027, 1, 27)][0]
    t0 = int(datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc).timestamp())
    grid = hour_grid(t0, 2, 4)
    # Dec avg flat at 3.64 (=100-96.36); Jan contract jumps from 96.36 to 96.46 at 14:00 UTC
    flat = [(g, 96.36) for g in grid]
    jan_bars = [(g, 96.36 if g < t0 + 1800 else 96.46) for g in grid]
    zq = {(2026, 12): flat, (2027, 1): jan_bars, (2027, 2): jan_bars}
    effr = [(date(2026, 12, 9), 3.64)]
    out = futures_paths(grid, zq, effr, fed, [jan])
    pts = out[jan.meeting_id]
    assert pts[0][1] == pytest.approx(0.0, abs=1e-6)
    # Jan meeting effective Jan 28: N=27, M=4 < 8 and Feb has no meeting -> next-month rule: -10bp
    assert pts[-1][1] == pytest.approx(-10.0, abs=1e-6)


def test_pm_path_forward_fills():
    grid = [0, H, 2 * H]
    mk = [(Bucket(0, 0), [(0, (0.59, 0.61, None)), (2 * H, (0.39, 0.41, None))]),
          (Bucket(-25, -25), [(0, (0.39, 0.41, None)), (2 * H, (0.59, 0.61, None))])]
    out = pm_path(grid, mk)
    assert [round(v, 6) for _, v in out] == [-10.0, -10.0, -15.0]
