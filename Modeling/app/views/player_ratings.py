# A tab of the app: run by sections/*.py with `state` already defined.
"""Current player ratings (the pre-match version the model uses) and how they moved."""
import pandas as pd
import plotly.express as px
import streamlit as st

from common import A, get_state
from engine import config as cfg

state = get_state()

st.caption("1-99 percentiles within the league, season and main position, from each player's last 5 appearances "
           "shrunk toward his last 20 (your attribute formula). 50 = an average player of his position. "
           "These are the ratings the prediction model uses: defensive actions are NOT possession-adjusted here.")

sq = state["squads"]
league = st.selectbox("League", A.leagues(state))
sq = sq[sq["team"].map(state["team_league"]) == league]
c1, c2, c3 = st.columns([2, 1, 1])
teams = c1.multiselect("Teams", sorted(sq["team"].unique()))
pos = c2.selectbox("Position", ["FW", "MF", "DF", "GK"])
min_minutes = c3.number_input("Min minutes this season", 0, 3000, 270, step=90)

attrs = list(cfg.GK_ATTRIBUTES) if pos == "GK" else list(cfg.OUTFIELD_ATTRIBUTES)
d = sq[(sq["main_position"] == pos) & (sq["season_minutes"].fillna(0) >= min_minutes)]
if teams:
    d = d[d["team"].isin(teams)]
cols = ["player", "team", "role", "season_minutes"] + attrs
t = d[cols].sort_values(attrs[0], ascending=False).set_index("player")
st.dataframe(t.style.background_gradient(cmap="Blues", subset=attrs, vmin=1, vmax=99).format("{:.0f}", subset=attrs + ["season_minutes"], na_rep="–"),
             use_container_width=True, height=460)

st.subheader("One player over time")
names = sorted(d["player"].unique()) or sorted(sq["player"].unique())
c1, c2 = st.columns([1, 2])
player = c1.selectbox("Player", names)
pid = sq.loc[sq["player"] == player, "player_id"].iloc[0]
hist = state["player_history"]
h = hist[hist["player_id"] == pid].sort_values("kickoff_utc")
p_pos = h["main_position"].iloc[-1] if len(h) else pos
p_attrs = list(cfg.GK_ATTRIBUTES) if p_pos == "GK" else list(cfg.OUTFIELD_ATTRIBUTES)
chosen = c2.multiselect("Attributes", p_attrs, default=p_attrs[:3])
if chosen and len(h):
    long = h.melt(id_vars=["kickoff_utc", "team"], value_vars=chosen, var_name="attribute", value_name="rating")
    fig = px.line(long, x="kickoff_utc", y="rating", color="attribute", markers=True, hover_data=["team"])
    fig.update_layout(height=400, yaxis_range=[0, 100], xaxis_title="rating before the match on",
                      margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, use_container_width=True)
    st.caption("Gaps = matches where he had too few recent minutes to be rated (the model then uses 50).")
