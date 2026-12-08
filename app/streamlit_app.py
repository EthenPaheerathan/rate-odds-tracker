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

tab_gap, tab_prem, tab_fric, tab_acc, tab_news = st.tabs(
    ["Gaps", "Risk premium", "Frictions", "Accuracy", "News reactions"])
cfg = sources()

with tab_gap:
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

# ---- risk premium --------------------------------------------------------------------
with tab_prem:
    pcfg = cfg.get("premium", {})
    st.markdown(
        f"Futures and OIS prices are not pure forecasts. People holding them want paying for rate risk, "
        f"so on average the {rates_name}-implied rate has sat **above** the rate that was later set. "
        "Prediction markets carry no such hedging premium in principle. So part of a negative gap "
        "(prediction market expects a lower rate) can be premium rather than disagreement.")
    st.caption("Premium table: average excess returns on fed funds futures by months ahead, 1988-2005 "
               "(Piazzesi & Swanson 2008, J. Monetary Economics). It varies over time and was near zero when "
               "rates were at zero, so treat the scale as an assumption to play with.")
    scale = st.slider("Premium scale (1 = historical average, 0 = no premium)", 0.0, 1.5,
                      float(pcfg.get("default_scale", {}).get(cb, 1.0)), 0.1)
    pt = dd.premium_table(con, asof, cb, scale, pcfg.get("table_bp"))
    if pt.empty:
        st.info("No rates-market rows for this date.")
    else:
        fmtp = {c: st.column_config.NumberColumn(format="%+.1f") for c in pt.columns if c.endswith("bp")}
        fmtp.update({c: st.column_config.ProgressColumn(c, format="percent", min_value=0, max_value=1)
                     for c in pt.columns if c.endswith("share explained")})
        st.dataframe(pt, hide_index=True, width="stretch", column_config=fmtp)
        st.caption("Share explained: how much of the gap disappears once the premium is taken out of the "
                   "rates-market expectation (0% if the premium pushes the other way). 'Extrapolated' means the "
                   "meeting is beyond the 6-month range of the study.")
        long = pt.melt(id_vars=["Meeting"], value_vars=[c for c in pt.columns if c.endswith("gap bp") or
                                                        c.endswith("gap ex-premium bp")],
                       var_name="Series", value_name="bp").dropna()
        if len(long):
            fig = px.bar(long, x="Meeting", y="bp", color="Series", barmode="group",
                         labels={"bp": "Gap (bp)"})
            fig.add_hline(y=0, line_color="grey", line_width=1)
            st.plotly_chart(fig, width="stretch")
    if len(acc := dd.accuracy_summary(con, cb)):
        r = acc[acc.source == "Rates market"]
        if len(r):
            st.caption("Measured so far: average error of the rates-market expectation (expected minus actual "
                       "change) by days before the decision: " +
                       ", ".join(f"{int(h)}d {e:+.1f}bp (n={int(n)})" for h, e, n in
                                 zip(r.horizon_days, r.mean_error_bp, r.meetings)) +
                       ". A consistently positive error is what a premium would look like.")

# ---- frictions -----------------------------------------------------------------------
with tab_fric:
    fcfg = cfg.get("frictions", {})
    st.markdown(
        "A quoted probability is only pinned down to within half the bid-ask spread plus the trading fee: "
        "nobody can usefully push a price that sits inside that band. Summed over the outcomes, that gives a "
        "band around each prediction market's expected change. **A gap inside the band can be explained by "
        "frictions alone.**")
    ft = dd.friction_table(con, asof, cb, {"kalshi": fcfg.get("kalshi_fee_rate", 0.07),
                                           "polymarket": fcfg.get("polymarket_fee_rate", 0.05)},
                           fcfg.get("missing_side_cost", 0.05))
    if ft.empty:
        st.info("Frictions need the day's live quotes (bid/ask), which only the daily run stores, not the backfill.")
    else:
        st.dataframe(ft, hide_index=True, width="stretch", column_config={
            "Gap bp": st.column_config.NumberColumn(format="%+.1f"),
            "Friction band +/- bp": st.column_config.NumberColumn(format="%.1f"),
            "Avg cost per bucket (pp)": st.column_config.NumberColumn(format="%.2f")})
    st.caption(
        f"Fees (taker, per $1 contract, rate x P x (1-P)): Kalshi {fcfg.get('kalshi_fee_rate', 0.07)}, "
        f"Polymarket {fcfg.get('polymarket_fee_rate', 0.05)} (Economics category), as of {fcfg.get('retrieved_on', '?')}. "
        "Where one side of the book is empty a 5c half spread stands in. Not counted: position limits, "
        "capital tied up until the meeting, deposit/withdrawal costs and who is allowed to use each venue, "
        "all of which also let gaps persist. See the README.")

# ---- accuracy ------------------------------------------------------------------------
with tab_acc:
    st.markdown(
        "After each decision, every source's earlier forecast is scored against what happened: the "
        "probability it put on the actual outcome, the Brier score (0 is perfect, lower is better) and the error "
        "of its expected change. Run `python -m rate_odds score` (the daily task does it for you).")
    oc = dd.outcomes(con, cb)
    acc = dd.accuracy_summary(con, cb)
    if acc.empty:
        st.info("No scores yet. They need snapshots from before a decision: keep the daily task running, or "
                "backfill (`python -m rate_odds backfill --start 2026-09-01`) and then run `python -m rate_odds score`.")
    else:
        st.caption("Decisions scored: " + ", ".join(f"{d} {x:+.0f}bp" for d, x in zip(oc.decision_date, oc.actual_delta_bp)))
        fig = px.bar(acc, x="horizon_days", y="brier", color="source", barmode="group",
                     labels={"horizon_days": "Days before decision", "brier": "Average Brier score (lower is better)",
                             "source": "Source"})
        fig.update_xaxes(type="category")
        st.plotly_chart(fig, width="stretch")
        st.dataframe(acc.rename(columns={"source": "Source", "horizon_days": "Days before", "meetings": "Meetings",
                                         "brier": "Brier", "log_score": "Log score", "prob_actual": "P(actual)",
                                         "mean_error_bp": "Mean error bp", "mean_abs_error_bp": "Mean abs error bp"}),
                     hide_index=True, width="stretch", column_config={
                         "P(actual)": st.column_config.NumberColumn(format="percent"),
                         "Brier": st.column_config.NumberColumn(format="%.3f"),
                         "Log score": st.column_config.NumberColumn(format="%.2f"),
                         "Mean error bp": st.column_config.NumberColumn(format="%+.1f"),
                         "Mean abs error bp": st.column_config.NumberColumn(format="%.1f")})
        st.caption("Few meetings so far, so differences are not yet statistically meaningful. "
                   "Rates-market probabilities use the two-outcome split, so they can put 0% on a surprise.")
        with st.expander("Every scored forecast"):
            st.dataframe(dd.accuracy_detail(con, cb), hide_index=True, width="stretch")

# ---- news reactions ------------------------------------------------------------------
with tab_news:
    st.markdown(
        "Which market moves first when news lands (US CPI releases, FOMC and MPC decisions, any speeches you add "
        "to `config/events.yaml`)? For each event and the next two meetings, each source's expected change is "
        "rebuilt hour by hour. 'Hours to half' is how long a source took to make half of its total move over the "
        "next 24 hours. Run `python -m rate_odds leadlag --days 30` (the daily task runs it for the last 10 days).")
    lt = dd.leadlag_table(con, cb, material_only=not st.checkbox("Include events where nothing moved", False))
    if lt.empty:
        st.info("No event data yet. Run `python -m rate_odds leadlag --days 30` after an event.")
    else:
        counts = dd.leadlag_counts(lt)
        if len(counts):
            st.dataframe(counts, hide_index=True, width="stretch")
        st.dataframe(lt, hide_index=True, width="stretch", column_config={
            c: st.column_config.NumberColumn(format="%+.1f" if "move" in c or "lead" in c else "%.1f")
            for c in lt.columns if c.endswith("bp") or c.endswith("(h)") or c.endswith("half")})
        pick_ev = st.selectbox("Show one event", [f"{e} | {m}" for e, m in zip(lt.Event, lt.Meeting)])
        e_id, m_d = pick_ev.split(" | ")
        path = dd.event_path(con, e_id, f"{prefix}{m_d}")
        if len(path):
            fig = px.line(path, x="ts_utc", y="expected_delta_bp", color="Source", markers=True,
                          labels={"ts_utc": "Time (UTC)", "expected_delta_bp": f"Expected change at {m_d} (bp)"})
            t0 = lt[(lt.Event == e_id) & (lt.Meeting == m_d)].iloc[0]["Time (UTC)"]
            fig.add_vline(x=pd.Timestamp(t0, tz="UTC").timestamp() * 1000, line_dash="dot", line_color="grey")
            st.plotly_chart(fig, width="stretch")
    st.caption("Hourly bars are the finest free history for all three sources, so a lead of less than an hour "
               "shows as 'same hour'. Yahoo keeps 60-minute futures bars for about two years and only for contracts "
               "it still lists, so older events may lack the rates line. The BoE has no free intraday rates "
               "series: BoE events compare Kalshi with Polymarket only.")

st.caption("Sources: Federal Reserve Bank of New York (EFFR), Federal Reserve Board (FOMC calendar), "
           "Bank of England (OIS curve, Bank Rate, SONIA, MPC dates), "
           "Kalshi and Polymarket public market data, Yahoo Finance (fed funds futures). For personal research use.")
