# A tab of the app: run by sections/*.py with `state` already defined.
"""How every team plays right now (the same pre-match style the model uses), compared with the league."""
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from common import A, HOME, get_state
from engine import config as cfg
from engine.team_style import style_labels

state = get_state()

st.caption("Each number is a z-score: how many standard deviations a team is above (+) or below (−) the average "
           "team of its own league today. Built from the last 5 matches, the season so far and last season. These are the "
           "features the model sees before the next match.")

league = st.selectbox("League", A.leagues(state))
teams = A.current_teams(state, league)
cur = pd.concat([A._style_row(state, t, -1) for t in teams]).set_index("team")
traits = list(cfg.STYLE_TRAITS)
z = cur[[f"style_{t}" for t in traits]].rename(columns=lambda c: A.TRAIT_TEXT.get(c[6:], c[6:]))

# ------------------------------------------------------------------ table in words
st.subheader("In words")
st.dataframe(pd.DataFrame({"style (|z| ≥ 1)": [style_labels(cur.loc[t].to_dict()) for t in teams]}, index=teams),
             use_container_width=True, height=300)

# ------------------------------------------------------------------ heatmap
st.subheader("Every trait, every team")
groups = {
    "Possession & build-up": ["pass volume", "pass accuracy", "possession", "long-ball share", "crossing share", "dribbling"],
    "Attack": ["shot volume", "shots on target", "shot accuracy", "share of shots from the box", "xG created",
               "big chances", "touches in the box", "corners", "goals scored"],
    "Defence": ["defensive actions", "aerial duels share", "shots allowed", "shots on target allowed",
                "xG allowed", "passes allowed", "goals conceded"],
    "Discipline": ["fouling", "cards", "fouls drawn", "cards drawn"],
}
g = st.radio("Group", list(groups), horizontal=True)
sort_by = st.selectbox("Sort teams by", groups[g])
h = z[groups[g]].sort_values(sort_by, ascending=False)
fig = px.imshow(h, color_continuous_scale="RdBu_r", zmin=-2.5, zmax=2.5, aspect="auto", text_auto=".1f")
fig.update_layout(height=640, margin=dict(l=10, r=10, t=10, b=10), coloraxis_colorbar=dict(title="z"))
st.plotly_chart(fig, use_container_width=True)

# ------------------------------------------------------------------ scatter
st.subheader("Two traits against each other")
c1, c2 = st.columns(2)
xs = c1.selectbox("X axis", list(z.columns), index=list(z.columns).index("pass volume"))
ys = c2.selectbox("Y axis", list(z.columns), index=list(z.columns).index("long-ball share"))
fig = go.Figure(go.Scatter(x=z[xs], y=z[ys], mode="markers+text", text=z.index, textposition="top center",
                           marker=dict(size=12, color=HOME, line=dict(width=1, color="white"))))
fig.add_hline(y=0, line=dict(color="#999", dash="dash")); fig.add_vline(x=0, line=dict(color="#999", dash="dash"))
fig.update_layout(height=600, xaxis_title=f"{xs} (z)", yaxis_title=f"{ys} (z)", margin=dict(l=10, r=10, t=10, b=10))
st.plotly_chart(fig, use_container_width=True)

# ------------------------------------------------------------------ one team through the season
st.subheader("One team through the season")
c1, c2 = st.columns([1, 2])
team = c1.selectbox("Team", teams)
chosen = c2.multiselect("Traits", list(z.columns), default=["pass volume", "long-ball share", "shots allowed"])
hist = state["style"].merge(state["matches"][["match_id", "season", "kickoff_utc", "played"]], on="match_id")
hist = hist[(hist["team"] == team) & (hist["season"] == state["current_season"]) & hist["played"]]
if chosen and not hist.empty:
    inv = {v: k for k, v in A.TRAIT_TEXT.items()}
    long = pd.melt(hist, id_vars="kickoff_utc", value_vars=[f"style_{inv[c]}" for c in chosen],
                   var_name="trait", value_name="z")
    long["trait"] = long["trait"].str[6:].map(A.TRAIT_TEXT)
    fig = px.line(long, x="kickoff_utc", y="z", color="trait", markers=True)
    fig.add_hline(y=0, line=dict(color="#999", dash="dash"))
    fig.update_layout(height=380, xaxis_title="before the match on", margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, use_container_width=True)
