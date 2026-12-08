"""Rate odds dashboard: where prediction markets and fed funds futures disagree.

Run locally (PowerShell, from the repo folder, with the venv active):
    streamlit run app\\streamlit_app.py

Local use only. Do not host this publicly: it shows Kalshi/Polymarket data whose licences
forbid redistribution (CLAUDE.md section 8).
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rate_odds import dashboard_data as dd  # noqa: E402
from rate_odds.config import repo_path, sources  # noqa: E402

st.set_page_config(page_title="Rate odds gap tracker", layout="wide")

db_path = repo_path(sources()["paths"]["db_path"])
if not db_path.exists():
    st.title("Rate odds gap tracker")
    st.info(f"No data yet. Run `python -m rate_odds daily` first. It creates {db_path}.")
    st.stop()

con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
cbs = dd.available_cbs(con)
if not cbs:
    st.info("The database has no rows yet. Run `python -m rate_odds daily`.")
    st.stop()

# ---- sidebar -------------------------------------------------------------------------
st.sidebar.header("Options")
cb = st.sidebar.radio("Central bank", cbs, format_func=lambda c: dd.CB_NAMES.get(c, c))
prefix = f"{cb.upper()}-"
rates_name = dd.RATES_SOURCE.get(cb, "Rates market")
dates = dd.asof_dates(con, cb)
asof = st.sidebar.selectbox("Data as of", dates, index=0)
venue_options = list(dd.VENUE_NAMES) if cb == "fed" else ["kalshi", "polymarket"]
venues = st.sidebar.multiselect("Prediction markets", venue_options, default=["kalshi", "polymarket"],
                                format_func=lambda v: dd.VENUE_NAMES[v])
show_low = st.sidebar.checkbox("Show low-confidence gaps", value=False,
                               help="Gaps built on thin or stale prediction-market prices. Hidden by default.")
x_axis = st.sidebar.radio("Chart x-axis", ["Date", "Days to meeting"])

# ---- header --------------------------------------------------------------------------
st.title(f"{dd.CB_NAMES.get(cb, cb)}: prediction markets vs {rates_name}")
st.caption(f"Gap = prediction market's expected rate change minus the {rates_name}-implied expected "
           "change, in basis points (1bp = 0.01 percentage points). Negative means the prediction market "
           f"expects a lower rate than the {rates_name} does. This is a measurement of disagreement, "
           "not a recommendation.")
if cb == "boe":
    st.caption("BoE notes: the OIS curve is a smoothed curve dated the previous business day, so the first "
               "meeting is the least reliable. The prediction-market prices are today's.")

age = (date.today() - date.fromisoformat(asof)).days
c1, c2, c3 = st.columns(3)
c1.metric("Data as of", asof)
c2.metric("Days old", age)
c3.metric("Meetings tracked", len(dd.meeting_table(con, asof, cb)))
if asof == dates[0] and age > 1:
    st.warning(f"Latest data is {age} days old. Has the daily task been running?")
stale = dd.stale_inputs(con, asof)
if stale:
    st.warning("Rates-market prices that look stale (no volume, unchanged): " + ", ".join(stale))

# ---- meeting table -------------------------------------------------------------------
st.subheader("Upcoming meetings")
table = dd.meeting_table(con, asof, cb)
view = table[[c for c in ["Meeting", "Days away", "Rate before", "Rates-market odds", "Rates E[change] bp"]
              if c in table.columns]].copy()
for v in venues:
    e, g, q = f"{v}: E[change] bp", f"{v}: gap bp", f"{v}: confidence"
    name = dd.SHORT_NAMES[v]
    if e in table.columns:
        view[f"{name} E[change] bp"] = table[e]
    if g in table.columns:
        gap = table[g].copy()
        if not show_low and q in table.columns:
            gap[table[q] == "low"] = None
        view[f"{name} gap bp"] = gap
fmt = {c: st.column_config.NumberColumn(format="%+.1f") for c in view.columns if c.endswith("bp")}
fmt["Rate before"] = st.column_config.NumberColumn(
    "Upper bound before (%)" if cb == "fed" else "Bank Rate before (%)", format="%.2f")
fmt["Rates E[change] bp"] = st.column_config.NumberColumn(f"{rates_name} E[change] bp", format="%+.1f")
fmt["Rates-market odds"] = st.column_config.TextColumn(f"{rates_name} odds")
st.dataframe(view, hide_index=True, width="stretch", column_config=fmt)
if not show_low:
    st.caption("A gap shown as None is either low confidence (tick the box in the sidebar to see it) or has no market for that meeting.")

low = dd.low_confidence(con, asof)
if len(low):
    with st.expander(f"Why {len(low)} gap(s) are marked low confidence"):
        low = low.assign(venue=low.venue.map(dd.VENUE_NAMES))
        st.dataframe(low.rename(columns={"meeting_id": "Meeting", "venue": "Venue", "gap_bp": "Gap bp",
                                         "quality_notes": "Reason"}), hide_index=True, width="stretch")

# ---- outcome probabilities for one meeting -------------------------------------------
st.subheader("Outcome probabilities for one meeting")
mids = [r for r in table["Meeting"]] if len(table) else []
if mids:
    pick = st.selectbox("Meeting", mids)
    probs = dd.bucket_probs(con, asof, f"{prefix}{pick}", cb)
    if len(probs):
        fig = px.bar(probs, x="Outcome", y="Probability", color="Source", barmode="group",
                     category_orders={"Outcome": list(dict.fromkeys(probs["Outcome"]))})
        fig.update_yaxes(tickformat=".0%", range=[0, 1])
        st.plotly_chart(fig, width="stretch")
        vol = dd.volume_by_venue(con, asof)
        vol = vol[vol.meeting_id == f"{prefix}{pick}"]
        if len(vol):
            st.caption("Volume traded (contracts or $, as each venue reports it): " +
                       ", ".join(f"{dd.VENUE_NAMES.get(v, v)} {x:,.0f}" for v, x in zip(vol.venue, vol.volume)))

# ---- gap over time -------------------------------------------------------------------
st.subheader("Gap over time")
hist = dd.gap_history(con, include_low=show_low, cb=cb)
hist = hist[hist.venue.isin(venues)] if len(hist) else hist
if hist.empty:
    st.info("No history yet. It builds up as the daily task runs, or run "
            "`python -m rate_odds backfill --start 2026-09-01` to fill in the past.")
else:
    meetings_sel = st.multiselect("Meetings", sorted(hist.meeting_id.unique()),
                                  default=sorted(hist.meeting_id.unique())[:3],
                                  format_func=lambda m: m.replace(prefix, ""))
    h = hist[hist.meeting_id.isin(meetings_sel)].copy()
    h["Meeting"] = h.meeting_id.str.replace(prefix, "", regex=False)
    x = "asof_date" if x_axis == "Date" else "days_to_meeting"
    fig = px.line(h, x=x, y="gap_bp", color="Meeting", line_dash="venue_name", markers=True,
                  labels={"gap_bp": "Gap (bp)", "asof_date": "Date", "days_to_meeting": "Days to meeting",
                          "venue_name": "Venue"})
    fig.add_hline(y=0, line_color="grey", line_width=1)
    if x == "days_to_meeting":
        fig.update_xaxes(autorange="reversed")
    st.plotly_chart(fig, width="stretch")

st.caption("Sources: Federal Reserve Bank of New York (EFFR), Federal Reserve Board (FOMC calendar), "
           "Bank of England (OIS curve, Bank Rate, SONIA, MPC dates), "
           "Kalshi and Polymarket public market data, Yahoo Finance (fed funds futures). For personal research use.")
