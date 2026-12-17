# A tab of the app: run by sections/*.py with `state` already defined.
"""Compare players through a season, on three bases:
  1. rating within his own league   (percentile vs players of his league, season and position: what the model uses)
  2. rating across all three leagues (percentile vs every league's players: 'good in general', for Champions League)
  3. raw numbers per 90             (no percentiles at all)
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from engine import config as cfg
from common import get_state

state = get_state()


hist = state["player_history"]
perf = state["match_perf"]
OUT, GK = list(cfg.OUTFIELD_ATTRIBUTES), list(cfg.GK_ATTRIBUTES)
COLORS = ["#257de0", "#ec4647", "#2ca58d", "#f2a541", "#8e6cc2", "#6b7a8f"]

# per-90 stats you can plot raw: column -> label
RAW = {
    "npg_90": "Non-penalty goals per 90", "npxg_90": "Non-penalty xG per 90", "shots_90": "Shots per 90",
    "box_touches_90": "Touches in the box per 90", "finishing_adj": "Big-chance conversion % (shrunk)",
    "chances_created_90": "Chances created per 90", "assists_90": "Assists per 90",
    "crosses_acc_90": "Accurate crosses per 90", "dribbles_90": "Successful dribbles per 90",
    "fouled_90": "Fouls won per 90", "touches_90": "Touches per 90", "passes_90": "Passes per 90",
    "pass_pct": "Pass accuracy %", "final_third_passes_90": "Final-third passes per 90",
    "long_balls_acc_90": "Accurate long balls per 90", "duel_win_pct": "Duels won %",
    "ground_win_pct": "Ground duels won %", "aerials_won_90": "Aerials won per 90", "aerial_win_pct": "Aerials won %",
    "interceptions_90": "Interceptions per 90", "blocks_90": "Blocks per 90", "clearances_90": "Clearances per 90",
    "tackles_won_90": "Tackles won per 90", "recoveries_90": "Recoveries per 90", "fouls_90": "Fouls committed per 90",
    "yellows_90": "Yellow cards per 90", "goals_prevented_90": "Goals prevented per 90 (GK)",
    "save_pct": "Save % (GK)",
}

# ------------------------------------------------------------------ who and when
c1, c2 = st.columns([1, 4])
seasons = sorted(hist["season"].unique(), reverse=True)
season = c1.selectbox("Season", seasons)
h = hist[hist["season"] == season]
info = (h.sort_values("kickoff_utc").groupby("player_id")
          .agg(player=("player", "last"), team=("team", "last"), league=("league", "last"),
               pos=("main_position", "last"), minutes=("minutes_played", "sum")))
info = info.sort_values("minutes", ascending=False)
label = lambda p: f"{info.loc[p, 'player']} · {info.loc[p, 'team']} ({info.loc[p, 'league']}, {info.loc[p, 'pos']})"
defaults = [p for name in ["Raphinha", "Erling Haaland"] for p in info.index[info["player"] == name]]
players = c2.multiselect("Players (any league)", list(info.index), default=defaults[:2], format_func=label,
                         max_selections=len(COLORS))
if not players:
    st.info("Pick at least one player.")
    st.stop()
gk_only = all(info.loc[p, "pos"] == "GK" for p in players)
attrs = GK if gk_only else OUT

# ------------------------------------------------------------------ 1. season line chart
st.subheader("Through the season")
c1, c2 = st.columns([2, 2])
basis = c1.radio("Basis", ["Rating within his league", "Rating across all 3 leagues", "Raw numbers"],
                 horizontal=True)
if basis == "Raw numbers":
    stat = c2.selectbox("Stat", list(RAW), format_func=RAW.get, index=list(RAW).index("shots_90"))
else:
    attr = c2.selectbox("Attribute", attrs, index=0)
    col = attr if basis == "Rating within his league" else f"{attr} (all)"

fig = go.Figure()
for i, p in enumerate(players):
    color = COLORS[i % len(COLORS)]
    d = h[h["player_id"] == p].sort_values("kickoff_utc")
    name = info.loc[p, "player"]
    if basis == "Raw numbers":
        fig.add_scatter(x=d["matchday"], y=d[f"stat_{stat}"], mode="lines", name=f"{name}: form before the match",
                        line=dict(color=color, width=2.5),
                        customdata=d[["team"]], hovertemplate="MD %{x}<br>before the match: %{y:.2f}<extra></extra>")
        m = perf[(perf["player_id"] == p) & (perf["season"] == season)]
        fig.add_scatter(x=m["matchday"], y=m[f"stat_{stat}"], mode="markers", name=f"{name}: in the match",
                        marker=dict(color=color, size=8, opacity=0.55, line=dict(color="white", width=1)),
                        customdata=m[["minutes_played"]],
                        hovertemplate="MD %{x}<br>in the match: %{y:.2f} (%{customdata[0]} min)<extra></extra>")
    else:
        fig.add_scatter(x=d["matchday"], y=d[col], mode="lines+markers", name=name,
                        line=dict(color=color, width=2.5), marker=dict(size=6),
                        customdata=d[["team", "league"]],
                        hovertemplate="MD %{x}<br>%{y:.0f}<br>%{customdata[0]} (%{customdata[1]})<extra></extra>")
if basis != "Raw numbers":
    fig.add_hline(y=50, line=dict(color="#999", dash="dash"), annotation_text="average", annotation_position="right")
    fig.update_yaxes(range=[0, 100], title=f"{attr} rating (1-99)")
else:
    fig.update_yaxes(title=RAW[stat])
fig.update_layout(height=430, xaxis_title="matchday (rating going INTO that match)", margin=dict(l=10, r=10, t=10, b=10),
                  legend=dict(orientation="h", y=-0.2))
st.plotly_chart(fig, use_container_width=True)
st.caption({
    "Rating within his league": "Percentile among players of the same position in his own league and season "
                                "(the ratings the model uses). 50 = an average player of his league.",
    "Rating across all 3 leagues": "Percentile among players of the same position in all three leagues together "
                                   "(league grouping removed): is he good in general?",
    "Raw numbers": "Line = his per-90 form going into each match (last 5 shrunk toward last 20, the numbers behind "
                   "the ratings). Dots = what he did in that match (per 90, matches with 45+ minutes).",
}[basis])

# ------------------------------------------------------------------ 2. profile across every attribute
st.subheader("Profile: every attribute")
c1, c2 = st.columns([2, 2])
pbasis = c1.radio("Ratings", ["Within his league", "Across all 3 leagues"], horizontal=True, key="pbasis")
suffix = "" if pbasis == "Within his league" else " (all)"
when = c2.radio("Moment", ["Before his latest match", "Season average"], horizontal=True)
rows = {}
for p in players:
    d = h[(h["player_id"] == p)].sort_values("kickoff_utc")
    vals = d[[f"{a}{suffix}" for a in attrs]]
    rows[p] = vals.iloc[-1] if when == "Before his latest match" else vals.mean()
prof = pd.DataFrame(rows).T
prof.columns = attrs

fig = go.Figure()
for i, p in enumerate(players):
    if (info.loc[p, "pos"] == "GK") != gk_only:
        continue                                      # goalkeepers and outfield players have different attributes
    r = prof.loc[p].tolist()
    fig.add_scatterpolar(r=r + r[:1], theta=attrs + attrs[:1], name=info.loc[p, "player"], fill="toself",
                         line=dict(color=COLORS[i % len(COLORS)], width=2), opacity=0.55)
fig.update_layout(height=520, polar=dict(radialaxis=dict(range=[0, 100], tickvals=[25, 50, 75])),
                  legend=dict(orientation="h", y=-0.1), margin=dict(l=40, r=40, t=20, b=20))
st.plotly_chart(fig, use_container_width=True)
table = prof.rename(index=lambda p: info.loc[p, "player"]).round(0)
st.dataframe(table.style.background_gradient(cmap="RdYlGn", vmin=1, vmax=99, axis=None).format("{:.0f}", na_rep="–"),
             use_container_width=True)
if not gk_only and any(info.loc[p, "pos"] == "GK" for p in players):
    st.caption("Goalkeepers are left out of the radar when outfield players are selected.")
st.caption("Within his league: compared with his own league. Across all 3 leagues: the same stats ranked against "
           "every league together, so a 70 in La Liga and a 70 in Serie A mean the same thing.")
