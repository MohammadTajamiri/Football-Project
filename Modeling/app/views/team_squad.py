# A tab of the app: run by sections/*.py.
"""Squads: how many players of each band a team has in each line, its depth per role, and the weak spots of
each line compared with the other teams of its league. Built on the season-to-date Overall (Player EDA method)."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from common import get_state
from engine import overall as ov
from engine import squads as S

state = get_state()
T = state["overall"]
BAND_COLORS = {"Playing for their health": "#e15759", "Average": "#bab0ac", "Decent": "#9ecae1", "Good": "#59a14f",
               "Great": "#2e7d32", "Elite": "#f2b400", S.BACKUP: "#5f6b7a", "Wide midfielder (not rated)": "#3d4652"}
BAND_ORDER = list(BAND_COLORS)
STATUS_COLORS = {"Covered": "#2e7d32", "Starters, no cover": "#f2a541", "Short": "#e15759", "Hole": "#8b0000"}
WEAK = 5                                                    # bottom 5 of the league = a weakness


@st.cache_data(show_spinner=False)
def tables(season, scope, _stamp):
    sq = S.squad(state["player_history"], T, season, scope)
    return sq, S.line_ranks(sq)


st.subheader("Squads")
c = st.columns([1, 1.4, 1, 1.4])
season = c[0].selectbox("Season", sorted(T["season"].unique(), reverse=True))
scope = "European" if c[1].radio("Ratings", ["All 3 leagues (European)", "Within his league"],
                                 horizontal=True).startswith("All") else "league"
league = c[2].selectbox("League", ["Premier League", "La Liga", "Serie A"])
sq, ranks = tables(season, scope, state["built_at"])
lsq = sq[sq["league"] == league]
team = c[3].selectbox("Team", sorted(lsq["team"].unique()))
st.caption("Squad = everyone who played for the team this season (his latest team). Rated if he played 25% of the "
           "minutes; the others are backups. " + ("European ratings: one scale for all three leagues."
                                                   if scope == "European" else "Ratings within the team's league.")
           + " Defensive actions are possession-adjusted, so teams that keep the ball aren't marked down for "
           "defending less.")

# ------------------------------------------------------------------ 1. the league: players of each band per team
st.markdown(f"#### {league}: players of each band per team")
lines = st.multiselect("Lines", list(S.LINES.values()), default=list(S.LINES.values()))
x = lsq[lsq["line"].isin(lines)]
counts = x.groupby(["team", "band"]).size().unstack(fill_value=0).reindex(columns=BAND_ORDER, fill_value=0)
score = counts["Elite"] * 3 + counts["Great"] * 2 + counts["Good"]          # sort: best squads on top
counts = counts.loc[score.sort_values().index]
fig = go.Figure()
for b in BAND_ORDER:
    if counts[b].sum():
        fig.add_bar(y=counts.index, x=counts[b], orientation="h", name=b, marker_color=BAND_COLORS[b],
                    hovertemplate="%{y}: %{x} " + b + "<extra></extra>")
fig.update_layout(barmode="stack", height=60 + 24 * len(counts), xaxis_title="players",
                  legend=dict(orientation="h", y=1.02, yanchor="bottom"), margin=dict(l=10, r=10, t=10, b=10))
st.plotly_chart(fig, use_container_width=True)
st.caption("Sorted by elite × 3 + great × 2 + good.")

# ------------------------------------------------------------------ 2. the team: bands per line
t = sq[sq["team"] == team]
st.markdown(f"#### {team}")
m = st.columns(6)
for col, b in zip(m, ["Elite", "Great", "Good", "Decent", "Average", "Playing for their health"]):
    col.metric(b, int((t["band"] == b).sum()))
c1, c2 = st.columns([1, 1.25])
grid = (t.groupby(["line", "band"]).size().unstack(fill_value=0)
        .reindex(index=list(S.LINES.values()), columns=BAND_ORDER, fill_value=0))
grid = grid.loc[:, grid.sum() > 0]
names = t.groupby(["line", "band"])["player"].apply(lambda s: "<br>".join(s))
hover = [[names.get((ln, b), "") for b in grid.columns] for ln in grid.index]
fig = go.Figure(go.Heatmap(z=grid.values, x=grid.columns, y=grid.index, text=grid.values, texttemplate="%{text}",
                           customdata=hover, colorscale="Blues", showscale=False,
                           hovertemplate="%{y} · %{x}: %{z}<br>%{customdata}<extra></extra>"))
fig.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10), yaxis=dict(autorange="reversed"))
c1.markdown("**Players of each band, by line** (hover for names)")
c1.plotly_chart(fig, use_container_width=True)

show = t.sort_values(["line", "Overall"], ascending=[True, False])[
    ["player", "line", "role", "minutes", "Overall", "band", "last rating", "last rating season"]]
show["role"] = show["role"].map(lambda r: S.ROLE_LABEL.get(r, r))
c2.markdown("**The squad**")
c2.dataframe(show.style.format("{:.0f}", subset=["minutes", "Overall", "last rating"], na_rep="–")
             .background_gradient(cmap="RdYlGn", subset=["Overall"], vmin=1, vmax=99),
             use_container_width=True, hide_index=True, height=300)
c2.caption("Last rating = a backup's most recent earlier-season Overall, for reference only.")

# ------------------------------------------------------------------ 3. depth
st.markdown("#### Depth: Decent+ (60+) players per slot of a typical XI")
d = S.depth(sq, team)
fig = go.Figure()
fig.add_bar(y=d["role"], x=d["slots"], orientation="h", name="slots in the XI", marker_color="#5f6b7a",
            hovertemplate="%{y}: %{x} in the XI<extra></extra>")
fig.add_bar(y=d["role"], x=d["Decent+ players"], orientation="h", name="Decent+ players",
            marker_color=[STATUS_COLORS[s] for s in d["status"]], customdata=d["status"],
            hovertemplate="%{y}: %{x} Decent+ · %{customdata}<extra></extra>")
fig.update_layout(barmode="group", height=330, yaxis=dict(autorange="reversed"), xaxis_title="players",
                  legend=dict(orientation="h", y=-0.2), margin=dict(l=10, r=10, t=10, b=10))
c1, c2 = st.columns([1, 1.6])
c1.plotly_chart(fig, use_container_width=True)
c2.dataframe(d.drop(columns=["per slot"]).style.map(
    lambda s: f"color: {STATUS_COLORS.get(s, 'inherit')}; font-weight: 600", subset=["status"]),
    use_container_width=True, hide_index=True, height=300)
st.caption("Covered = two Decent+ players per slot · Starters, no cover = enough for the XI only · Short = fewer "
           "than the XI needs · Hole = none. Wide midfielders aren't rated (as in your Player EDA).")

# ------------------------------------------------------------------ 4. weaknesses per line
st.markdown(f"#### Lines vs the rest of {league}")
r = ranks[ranks["team"] == team]
of = int(r["of"].max()) if len(r) else 20
st.caption(f"Rank among the {of} teams of {league} (1 = best, longer bar = better). Each line's attribute = the "
           "average rating of its rated players, weighted by their minutes.")
cols = st.columns(4)
for col, (pos, line) in zip(cols, S.LINES.items()):
    x = r[r["line"] == line].set_index("attribute").reindex(["Overall"] + ov.ATTRIBUTES[pos]).dropna(subset=["rank"])
    if x.empty:
        col.markdown(f"**{line}**: no rated players")
        continue
    good = (x["of"] - x["rank"] + 1) / x["of"]
    fig = go.Figure(go.Bar(
        y=x.index, x=x["of"] - x["rank"] + 1, orientation="h",
        marker_color=[f"rgb({int(225 - 180 * g)},{int(80 + 110 * g)},{int(90 - 40 * g)})" for g in good],
        text=[f"{v:.0f}" for v in x["rank"]], textposition="outside", customdata=np.c_[x["value"], x["rank all"]],
        hovertemplate="%{y}: %{text} of " + str(of) + " · avg rating %{customdata[0]:.0f}"
                      + (" · %{customdata[1]:.0f} of 60 in Europe" if scope == "European" else "") + "<extra></extra>"))
    fig.update_layout(height=70 + 34 * len(x), xaxis=dict(range=[0, of + 3], showticklabels=False),
                      yaxis=dict(autorange="reversed"), margin=dict(l=10, r=10, t=30, b=10), title=line)
    col.plotly_chart(fig, use_container_width=True)

weak = r[r["rank"] > r["of"] - WEAK].sort_values("rank", ascending=False)
strong = r[r["rank"] <= WEAK].sort_values("rank")


def bullet(x, col):
    eu = f", {x['rank all']:.0f} of {x['of all']:.0f} in Europe" if scope == "European" else ""
    return f"- **{x['line']}: {x['attribute']}**: {x['rank']:.0f} of {x['of']:.0f}{eu} (avg {x['value']:.0f})"


c1, c2 = st.columns(2)
with c1:
    st.markdown(f"**Weaknesses** (bottom {WEAK} of the league)")
    st.markdown("\n".join(bullet(x, "red") for _, x in weak.iterrows()) or "None: no line attribute in the bottom 5.")
with c2:
    st.markdown(f"**Strengths** (top {WEAK})")
    st.markdown("\n".join(bullet(x, "green") for _, x in strong.iterrows()) or "–")
