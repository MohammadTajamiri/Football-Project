# A tab of the app: run by sections/*.py.
"""What the latest round did to every player's season-to-date Overall: ratings rebuilt with the new minutes added
(your Player EDA method) vs the ratings before that round."""
import numpy as np
import plotly.graph_objects as go
import streamlit as st

from common import get_state
from engine import overall as ov
from views.overall_ratings import BAND_COLORS, LEAGUE_COLORS, band_lines, filters

state = get_state()
T, ROUNDS = state["overall"], state["overall_rounds"]
STATUS_COLORS = {"Improved": "#2e7d32", "Maintained": "#9e9e9e", "Got worse": "#e15759",
                 "New (now has enough minutes)": "#257de0", "Dropped out (too few minutes)": "#f2a541",
                 "Didn't play": "#d0d0d0"}

st.subheader("Latest round: what it did to their Overall")
season, scope, pos, role = filters("chg")
c = ov.latest_change(T, season, scope)
c = c[c["position"] == pos]
if role != "All":
    c = c[c["role"] == role]
c1, c2 = st.columns([2, 1])
leagues = c1.multiselect("Leagues", list(LEAGUE_COLORS), default=list(LEAGUE_COLORS), key="chg_leagues")
show_idle = c2.checkbox("Show players who didn't play", value=False)
c = c[c["league"].isin(leagues)]
rd = ROUNDS[season]
st.caption("Latest round: " + ", ".join(
    f"{lg} matchday {rd[lg]['matchday']} ({rd[lg]['start']:%d %b}–{rd[lg]['end']:%d %b})" for lg in leagues if lg in rd)
    + f". Overall with every match up to the end of that round vs every match before it. Improved / got worse = "
      f"a change of {ov.CHANGE_POINTS}+ points. A player who didn't play can still move a little, because the "
      "others' records changed.")

# ---- summary counts
counts = c["status"].value_counts()
cols = st.columns(5)
for col, k in zip(cols, ["Improved", "Maintained", "Got worse", "New (now has enough minutes)", "Didn't play"]):
    col.metric(k, int(counts.get(k, 0)))

# ---- before vs now: above the diagonal = improved
d = c.dropna(subset=["Overall", "Overall before"])
if not show_idle:
    d = d[d["status"] != "Didn't play"]
fig = go.Figure()
for k, col in STATUS_COLORS.items():
    g = d[d["status"] == k]
    if g.empty:
        continue
    fig.add_scatter(x=g["Overall before"], y=g["Overall"], mode="markers", name=k,
                    marker=dict(color=col, size=9, opacity=0.8, line=dict(color="white", width=0.5)),
                    customdata=np.c_[g["player"], g["team"], g["league"], g["minutes in latest"].astype(int),
                                     g["change"], g["moved band"]],
                    hovertemplate="<b>%{customdata[0]}</b> (%{customdata[1]}, %{customdata[2]})<br>"
                                  "%{customdata[3]} min in the latest round<br>before %{x:.0f} → now %{y:.0f} "
                                  "(%{customdata[4]:+.0f})<br>%{customdata[5]}<extra></extra>")
for off, dash in [(0, "solid"), (ov.CHANGE_POINTS, "dot"), (-ov.CHANGE_POINTS, "dot")]:
    fig.add_scatter(x=[0, 100], y=[off, 100 + off], mode="lines", showlegend=False, hoverinfo="skip",
                    line=dict(color="#888", width=1, dash=dash))
band_lines(fig, labels=False)
for (lo, _, _), col in zip(ov.BANDS[1:], BAND_COLORS[1:]):
    fig.add_hline(y=lo, line=dict(color=col, width=1.5, dash="dot"))
fig.update_layout(height=560, xaxis=dict(range=[0, 101], title="Overall before the round"),
                  yaxis=dict(range=[0, 101], title="Overall now"), legend=dict(orientation="h", y=-0.15),
                  margin=dict(l=10, r=10, t=10, b=10))
st.plotly_chart(fig, use_container_width=True)
st.caption("Above the diagonal = the round lifted him, below = it dragged him down. Dotted lines = the bands.")

# ---- the table
order = st.radio("Sort", ["Biggest drop", "Biggest rise", "Moved band"], horizontal=True)
t = c if show_idle else c[c["status"] != "Didn't play"]
if order == "Moved band":
    t = t[t["moved band"] != ""].sort_values("change")
else:
    t = t.sort_values("change", ascending=order == "Biggest drop", na_position="last")
cols = ["player", "team", "league", "role", "minutes in latest", "Overall before", "Overall", "change", "status",
        "moved band"]
st.dataframe(t[cols].style.format("{:.0f}", subset=["minutes in latest", "Overall before", "Overall"], na_rep="–")
             .format("{:+.0f}", subset=["change"], na_rep="–")
             .background_gradient(cmap="RdYlGn", subset=["change"], vmin=-20, vmax=20),
             use_container_width=True, hide_index=True, height=420)
