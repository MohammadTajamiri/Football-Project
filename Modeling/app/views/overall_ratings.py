# A tab of the app: run by sections/*.py.
"""Season-to-date Overall (your Player EDA method) and the position attributes: where every player sits in his
league, or in all three leagues together, with the bands you defined."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from common import get_state
from engine import overall as ov

state = get_state()
T, ROUNDS = state["overall"], state["overall_rounds"]

POSITIONS = {"Forwards": "FW", "Midfielders": "MF", "Defenders": "DF", "Goalkeepers": "GK"}
LEAGUE_COLORS = {"Premier League": "#7b4dd6", "La Liga": "#ec4647", "Serie A": "#257de0"}
BAND_COLORS = ["#e15759", "#bab0ac", "#9ecae1", "#59a14f", "#2e7d32", "#f2b400"]


def filters(prefix):
    """The shared dropdowns of both Overall tabs."""
    c = st.columns([1, 1.4, 1, 1])
    season = c[0].selectbox("Season", sorted(T["season"].unique(), reverse=True), key=f"{prefix}_season")
    scope = c[1].radio("Compared with", ["Players of his league", "All 3 leagues (European)"], horizontal=True,
                       key=f"{prefix}_scope")
    pos = POSITIONS[c[2].selectbox("Position", list(POSITIONS), key=f"{prefix}_pos")]
    roles = sorted(T.loc[(T["position"] == pos) & T["role"].notna(), "role"].unique())
    role = c[3].selectbox("Role", ["All"] + roles, key=f"{prefix}_role")
    return season, "league" if scope.startswith("Players") else "European", pos, role


def band_lines(fig, axis="x", labels=True):
    for (lo, hi, name), col in zip(ov.BANDS, BAND_COLORS):
        hi = min(hi, 100)
        if axis == "x":
            fig.add_vrect(x0=lo, x1=hi, fillcolor=col, opacity=0.08, line_width=0, layer="below")
            if lo > 0:
                fig.add_vline(x=lo, line=dict(color=col, width=1.5, dash="dot"))
            if labels:
                fig.add_annotation(x=(lo + hi) / 2, y=1.0, yref="paper", text=f"<b>{name}</b><br>{lo}-{hi}",
                                   showarrow=False, font=dict(size=11, color=col), yanchor="bottom")


if __name__ == "__main__":
    st.subheader("Overall and position attributes")
    season, scope, pos, role = filters("dist")
    s = T[(T["season"] == season) & (T["scope"] == scope) & (T["moment"] == "now") & (T["position"] == pos)]
    if role != "All":
        s = s[s["role"] == role]
    c1, c2 = st.columns([1, 2])
    attr = c1.selectbox("Rating", ["Overall"] + ov.ATTRIBUTES[pos])
    leagues = c2.multiselect("Leagues", list(LEAGUE_COLORS), default=list(LEAGUE_COLORS))
    s = s[s["league"].isin(leagues)].dropna(subset=[attr])
    if s.empty:
        st.info("No rated players for this choice.")
        st.stop()
    rd = ROUNDS[season]
    st.caption("Season to date: " + ", ".join(f"{lg} through matchday {rd[lg]['matchday']}" for lg in leagues if lg in rd)
               + ". Rated if he played 25% of the minutes. " +
               ("Each league is ranked on its own, so every league has the same share in each band."
                if scope == "league" else "All three leagues are ranked together: a league's dots sit further "
                                          "right if its players are better than the others'.") + " Defensive actions are possession-adjusted.")

    # ---- the distribution: one row of dots per league, hover for the name
    rng = np.random.default_rng(0)
    fig = go.Figure()
    order = [lg for lg in LEAGUE_COLORS if lg in leagues]
    for i, lg in enumerate(order):
        d = s[s["league"] == lg]
        y = i + rng.uniform(-0.3, 0.3, len(d))
        fig.add_scatter(
            x=d[attr], y=y, mode="markers", name=lg,
            marker=dict(color=LEAGUE_COLORS[lg], size=np.clip(d["minutes_played"] / 90, 4, 14) + 2, opacity=0.75,
                        line=dict(color="white", width=0.5)),
            customdata=np.c_[d["player"], d["team"], d["role"], d["minutes_played"].astype(int), ov.band(d[attr]).values],
            hovertemplate="<b>%{customdata[0]}</b> (%{customdata[1]})<br>%{customdata[2]} · %{customdata[3]} min"
                          f"<br>{attr}: " + "%{x:.0f} · %{customdata[4]}<extra></extra>")
    band_lines(fig)
    fig.update_layout(height=170 + 120 * len(order), xaxis=dict(range=[0, 100], title=attr),
                      yaxis=dict(tickvals=list(range(len(order))), ticktext=order, range=[len(order) - 0.4, -0.6]),
                      showlegend=False, margin=dict(l=10, r=10, t=50, b=10))
    st.plotly_chart(fig, use_container_width=True)
    st.caption("One dot per player (bigger = more minutes). Hover for the name.")

    # ---- how many players in each band
    c1, c2 = st.columns([1, 1.3])
    s = s.assign(band=ov.band(s[attr]).values)
    counts = (s.groupby(["league", "band"]).size().unstack(fill_value=0).reindex(columns=ov.BAND_NAMES, fill_value=0))
    share = counts.div(counts.sum(axis=1), axis=0) * 100
    fig = go.Figure()
    for b, col in zip(ov.BAND_NAMES, BAND_COLORS):
        fig.add_bar(y=share.index, x=share[b], orientation="h", name=b, marker_color=col,
                    customdata=counts[b], hovertemplate=f"{b}: " + "%{customdata} players (%{x:.0f}%)<extra></extra>")
    fig.update_layout(barmode="stack", height=120 + 50 * len(share), xaxis_title="% of rated players",
                      legend=dict(orientation="h", y=-0.35), margin=dict(l=10, r=10, t=10, b=10))
    c1.markdown("**Players in each band**")
    c1.plotly_chart(fig, use_container_width=True)

    # ---- the ranking with every attribute of the position
    c2.markdown("**Ranking**")
    show = ["player", "team", "league", "role", "minutes_played", "band", attr] + \
           [a for a in ["Overall"] + ov.ATTRIBUTES[pos] if a != attr]
    tab = s.sort_values(attr, ascending=False)[show].rename(columns={"minutes_played": "min"})
    nums = [c for c in show if c in ["Overall"] + ov.ATTRIBUTES[pos]]
    c2.dataframe(tab.style.format("{:.0f}", subset=nums, na_rep="–")
                 .background_gradient(cmap="RdYlGn", subset=nums, vmin=1, vmax=99),
                 use_container_width=True, hide_index=True, height=420)
