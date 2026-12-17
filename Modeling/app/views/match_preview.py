# A tab of the app: run by sections/*.py with `state` already defined.
"""Match preview: pick a fixture (or any pairing), set both XIs and the referee, read how the game should flow.

Shown under Prediction. Run the app with:   streamlit run app/app.py
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from common import A, AWAY, GREY, HOME, get_state
from engine.team_style import style_labels

state = get_state()


# ------------------------------------------------------------------ 1. the match
c0, c1 = st.columns([1, 3])
league = c0.selectbox("League", A.leagues(state))
mode = c1.radio("Match", ["Upcoming fixture", "Any pairing"], horizontal=True)
if mode == "Upcoming fixture":
    up = A.upcoming_fixtures(state, league)
    if up.empty:
        st.info("No upcoming fixtures in the database. Switch to 'Any pairing'.")
        st.stop()
    labels = {r.match_id: f"MD {r.matchday} · {r.kickoff_utc:%a %d %b %H:%M} · {r.home_team} v {r.away_team}"
              for r in up.itertuples()}
    match_id = st.selectbox("Fixture", list(labels), format_func=labels.get)
    fx = up.set_index("match_id").loc[match_id]
    home, away = fx["home_team"], fx["away_team"]
else:
    teams = A.current_teams(state, league)
    c1, c2 = st.columns(2)
    home = c1.selectbox("Home team", teams, index=0)
    away = c2.selectbox("Away team", [t for t in teams if t != home], index=0)
    match_id = None

refs = A.referee_options(state, league)
avg_name = f"{league} average"
ref_label = lambda r: (r if r == avg_name else
                       f"{r}  ({int(refs.loc[r, 'matches'])} matches · {refs.loc[r, 'ref_cards_pg']:.1f} cards · "
                       f"{refs.loc[r, 'ref_fouls_pg']:.1f} fouls per match)")
referee = st.selectbox("Referee", list(refs.index), format_func=ref_label,
                       help="Leave on the league average until the appointment is announced. "
                            "La Liga and Serie A referees only have 2026/27 matches in the database.")


# ------------------------------------------------------------------ 2. the two XIs
def lineup_editor(team, side, color):
    sq = A.squad(state, team)
    info = sq.set_index("player_id")
    label = lambda p: info.loc[p, "player"]
    detail = lambda p: f"{info.loc[p, 'main_position']}" + (
        f" · {info.loc[p, 'role']}" if pd.notna(info.loc[p, "role"]) and info.loc[p, "role"] != "Goalkeeper" else "")
    default_f, default_slots = A.default_lineup(state, team)
    box = st.expander(f"{team}: edit the starting XI", expanded=False)
    with box:
        formation = st.selectbox("Formation", list(A.FORMATIONS), index=list(A.FORMATIONS).index(default_f),
                                 key=f"{side}_{team}_formation")
        slots = default_slots if formation == default_f else A.layout(state, team, default_slots, formation)
        # one row per line of the formation: GK / defence / midfield / attack
        names = A.FORMATIONS[formation]
        lines, current = [], []
        for i, slot in enumerate(names):
            if current and A.SLOT_UNIT[slot] != A.SLOT_UNIT[names[current[-1]]]:
                lines.append(current); current = []
            current.append(i)
        lines.append(current)
        chosen = [None] * len(names)
        for line in lines:
            cols = st.columns(len(line))
            for c, i in zip(cols, line):
                unit = A.SLOT_UNIT[names[i]]
                options = (list(sq.loc[sq["main_position"] == unit, "player_id"])
                           + list(sq.loc[sq["main_position"] != unit, "player_id"]))
                default = slots[i] if i < len(slots) and slots[i] in options else options[0]
                chosen[i] = c.selectbox(names[i], options, index=options.index(default), format_func=label,
                                        key=f"{side}_{team}_{formation}_{i}")
                c.caption(detail(chosen[i]))
        st.caption("Pre-filled with the last XI. The model uses each player's main position (GK/DF/MF/FW), "
                   "as in training; the slot only places him.")
    by_line = " | ".join(", ".join(info.loc[chosen[i], "player"] for i in line) for line in lines)
    st.markdown(f"<span style='color:{color};font-weight:600'>{team}</span> ({formation}): {by_line}",
                unsafe_allow_html=True)
    return chosen


st.markdown("#### Starting XIs")
home_ids = lineup_editor(home, "home", HOME)
away_ids = lineup_editor(away, "away", AWAY)
for team, ids in [(home, home_ids), (away, away_ids)]:
    if len(set(ids)) < 11:
        st.error(f"{team}: a player is picked twice. Every slot needs a different player.")
        st.stop()

# ------------------------------------------------------------------ 3. prediction
summary, X = A.predict_match(state, home, away, home_ids, away_ids, referee, match_id)

st.divider()
st.header(f"{home}  v  {away}")
s1, s2 = st.columns(2)
for col, side, team, color in [(s1, 0, home, HOME), (s2, 1, away, AWAY)]:
    col.markdown(f"<span style='color:{color};font-weight:600'>{team} usually:</span> "
                 f"{style_labels(X.iloc[side].to_dict())}",
                 unsafe_allow_html=True)

st.subheader("How the match should flow")
fig = go.Figure()
s = summary.iloc[::-1]
share_h = s["home"] / s["total"] * 100
fig.add_bar(y=s["label"], x=share_h, orientation="h", marker_color=HOME, name=home,
            text=[f"{r.home:.1f}  ({r.home_range[0]}–{r.home_range[1]})" for r in s.itertuples()],
            textposition="inside", insidetextanchor="start", hoverinfo="skip", textfont=dict(color="white"))
fig.add_bar(y=s["label"], x=100 - share_h, orientation="h", marker_color=AWAY, name=away,
            text=[f"{r.away:.1f}  ({r.away_range[0]}–{r.away_range[1]})" for r in s.itertuples()],
            textposition="inside", insidetextanchor="end", hoverinfo="skip", textfont=dict(color="white"))
for r in s.itertuples():
    lead, p = (home, r.p_home_more) if r.p_home_more >= r.p_away_more else (away, r.p_away_more)
    fig.add_annotation(x=101, y=r.label, text=f"<b>{lead}</b> more: {p:.0%}", showarrow=False,
                       xanchor="left", font=dict(size=12))
fig.add_vline(x=50, line=dict(color="white", width=2))
fig.update_layout(barmode="stack", height=380, margin=dict(l=10, r=200, t=10, b=10),
                  xaxis=dict(range=[0, 100], showticklabels=False, showgrid=False),
                  legend=dict(orientation="h", y=-0.08),
                  plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
st.plotly_chart(fig, use_container_width=True)
st.caption("Bars = each team's share of the predicted match total; numbers = prediction and 80% range. "
           "The percentage = how often that team ends up with more, from 20,000 simulated matches.")

table = pd.DataFrame({
    "Stat": summary["label"],
    home: [f"{r.home:.1f}  ({r.home_range[0]}–{r.home_range[1]})" for r in summary.itertuples()],
    away: [f"{r.away:.1f}  ({r.away_range[0]}–{r.away_range[1]})" for r in summary.itertuples()],
    f"{home} more": summary["p_home_more"].map("{:.0%}".format),
    "Level": summary["p_equal"].map("{:.0%}".format),
    f"{away} more": summary["p_away_more"].map("{:.0%}".format),
    "Match total": [f"{r.total:.1f}  ({r.total_range[0]}–{r.total_range[1]})" for r in summary.itertuples()],
    "League avg total": summary["league_avg_total"].round(1),
}).set_index("Stat")
st.dataframe(table, use_container_width=True)
st.info("**Read totals loosely.** In testing, the model picked the team with more 65–80% of the time, but match "
        "totals were hardly better than the league average (except passes). Trust the split more than the total.")

# ------------------------------------------------------------------ 3b. over / under
st.subheader("Over / under")
LABEL = dict(zip(summary["label"], summary["target"]))
SIDES = {home: "home", away: "away", "Match total": "total"}
start = pd.DataFrame({
    "Stat": list(LABEL),
    "Line on": "Match total",
    "Over / under": "Over",
    "Line": [max(0.5, round(r.total) - 0.5) for r in summary.itertuples()],
})
lines = st.data_editor(
    start, key=f"ou_{home}_{away}", num_rows="dynamic", hide_index=True, use_container_width=True,
    column_config={
        "Stat": st.column_config.SelectboxColumn(options=list(LABEL), required=True),
        "Line on": st.column_config.SelectboxColumn(options=list(SIDES), required=True),
        "Over / under": st.column_config.SelectboxColumn(options=["Over", "Under"], required=True),
        "Line": st.column_config.NumberColumn(min_value=0.0, step=0.5, format="%.1f", required=True,
                                              help="X.5 lines: over 1.5 goals = 2 or more, under 24.5 shots = 24 or "
                                                   "fewer. A whole number (e.g. 2) leaves out 'exactly 2'."),
    })
rows = []
for r in lines.dropna().itertuples(index=False):
    if r[1] not in SIDES:                                       # the fixture changed under an old row
        continue
    p, mu = A.over_under(state, summary, LABEL[r[0]], SIDES[r[1]], r[2], float(r[3]), league)
    rows.append({"Bet": f"{r[1]}: {r[2].lower()} {float(r[3]):g} {r[0].lower()}",
                 "Model's mean": round(mu, 1), "Chance": p * 100})
if rows:
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True, column_config={
        "Chance": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100)})
fac = A.ou_params(state)["factor"]
drift_txt = ", ".join(f"{A.TARGET_NAMES[t].lower()} {fac[(league, t)] - 1:+.0%}" for t in summary["target"]
                      if abs(fac.get((league, t), 1) - 1) >= 0.02)
st.caption("Edit the table above (add rows with +). The chance = the model's prediction, corrected for how far this "
           f"season's {league} has drifted from what the model expected so far"
           + (f" ({drift_txt})" if drift_txt else " (no stat off by 2% or more)")
           + ", with the spread of its past errors (negative binomial). The mean used is shown; the bars above stay "
             "uncorrected. Check how well past chances came true in Past Match Check.")

# ------------------------------------------------------------------ 4. why
st.subheader("Why")
tabs = st.tabs(list(summary["label"]))
for tab, t in zip(tabs, summary["target"]):
    with tab:
        cols = st.columns(2)
        for col, side, team, color in [(cols[0], 0, home, HOME), (cols[1], 1, away, AWAY)]:
            e = A.explain(state, t, X, side, top=6).iloc[::-1]
            f = go.Figure(go.Bar(y=e["why"], x=e["effect_%"], orientation="h",
                                 marker_color=[color if v > 0 else GREY for v in e["effect_%"]],
                                 text=e["effect_%"].map("{:+.1f}%".format), textposition="outside"))
            f.update_layout(title=f"{team}: biggest pushes on {A.TARGET_NAMES[t].lower()}", height=320,
                            margin=dict(l=10, r=40, t=40, b=10), xaxis_title="effect on the prediction (%)",
                            plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
            col.plotly_chart(f, use_container_width=True, key=f"why_{t}_{side}")

st.subheader("Matchups")
m1, m2 = st.columns(2)
for col, side, color in [(m1, 0, HOME), (m2, 1, AWAY)]:
    e = A.matchup_edges(X, side).iloc[::-1]
    f = go.Figure(go.Bar(y=e["matchup"], x=e["edge"], orientation="h",
                         marker_color=[color if v > 0 else GREY for v in e["edge"]],
                         text=e["edge"].map("{:+.0f}".format), textposition="outside"))
    f.update_layout(height=330, margin=dict(l=10, r=30, t=10, b=10), xaxis_title="rating edge (positive = edge)",
                    plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
    col.plotly_chart(f, use_container_width=True, key=f"mu_{side}")
st.caption("Matchups compare the average 1-99 ratings of the two units in the starting XIs.")
