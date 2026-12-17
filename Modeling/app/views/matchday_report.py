# A tab of the app: run by sections/*.py with `state` already defined.
"""Weekly report: how each player did in one week's games, against his rating going in, against himself and
against any other player. And how the team model did that week.

Match score = that single match rated 1-99 against every performance of the same position this season in all three
leagues (45+ minutes). 'vs himself' = match score - his pre-match rating across all 3 leagues (same scale).
"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from common import AWAY, GREY, HOME, get_state
from engine import config as cfg

state = get_state()


OUT, GK = list(cfg.OUTFIELD_ATTRIBUTES), list(cfg.GK_ATTRIBUTES)
# the raw numbers shown next to each attribute: (raw column, label)
EVIDENCE = {
    "Shooting": [("raw_shots_total", "shots"), ("raw_npxg", "npxG"), ("raw_goals", "goals")],
    "Finishing": [("raw_big_chances", "big chances"), ("raw_goals_bc", "scored")],
    "Creating": [("raw_chances_created", "chances created"), ("raw_assists", "assists")],
    "Dribbling": [("raw_dribbles_succeeded", "dribbles")],
    "Progression": [("raw_passes_total", "passes")],
    "Control": [("raw_passes_total", "passes")],
    "Duels": [("raw_tackles_won", "tackles won")],
    "Aerial": [("raw_aerial_duels_won", "aerials won")],
    "Defending": [("raw_interceptions", "interceptions"), ("raw_clearances", "clearances")],
    "Ball winning": [("raw_tackles_won", "tackles won"), ("raw_interceptions", "interceptions")],
    "Discipline": [("raw_fouls_committed", "fouls"), ("raw_yellow_cards", "yellows")],
    "Shot stopping": [("raw_saves", "saves"), ("raw_goals_conceded", "conceded")],
    "Distribution": [("raw_passes_total", "passes")],
}
# raw count : (per-90 form stat behind it, label) -> 'expected from his form' = form per 90 x minutes / 90
EXPECT = {"raw_goals": ("npg_90", "goals (non-pen. form)"), "raw_npxg": ("npxg_90", "npxG"),
          "raw_shots_total": ("shots_90", "shots"), "raw_chances_created": ("chances_created_90", "chances created"),
          "raw_assists": ("assists_90", "assists"), "raw_dribbles_succeeded": ("dribbles_90", "dribbles"),
          "raw_touches_opp_box": ("box_touches_90", "touches in the box"),
          "raw_tackles_won": ("tackles_won_90", "tackles won"), "raw_interceptions": ("interceptions_90", "interceptions"),
          "raw_clearances": ("clearances_90", "clearances"), "raw_aerial_duels_won": ("aerials_won_90", "aerials won"),
          "raw_fouls_committed": ("fouls_90", "fouls"), "raw_yellow_cards": ("yellows_90", "yellow cards")}

perf, hist, matches = state["match_perf"], state["player_history"], state["matches"]


def week_label(w):
    a, b = w.split("/")
    return f"{pd.Timestamp(a):%a %d %b} – {pd.Timestamp(b):%a %d %b %Y}"


# ------------------------------------------------------------------ the week
weeks = sorted(perf["week"].unique(), reverse=True)
n_matches = perf.groupby("week")["match_id"].nunique()
full = [x for x in weeks if n_matches[x] >= 10]                 # default: the latest week with a full round
c1, c2, c3 = st.columns([2, 1, 1])
week = c1.selectbox("Week (Friday to Thursday)", weeks, format_func=lambda x: f"{week_label(x)}  ({n_matches[x]} matches)",
                    index=weeks.index(full[0]) if full else 0)
league = c2.selectbox("League", ["All 3 leagues"] + list(cfg.LEAGUES.values()))
pos = c3.selectbox("Position", ["FW", "MF", "DF", "GK", "All outfield"])

w = perf[perf["week"] == week]
pre_cols = OUT + GK + [f"{a} (all)" for a in OUT + GK] + [c for c in hist.columns if c.startswith("stat_")]
pre = hist[["match_id", "player_id"] + pre_cols].rename(columns={a: f"pre {a}" for a in pre_cols})
w = w.merge(pre, on=["match_id", "player_id"], how="left")
# opponent and score
side = pd.concat([matches.assign(team=matches["home_team"], opponent=matches["away_team"],
                                 score=matches["home_score"].astype("Int64").astype(str) + "-" + matches["away_score"].astype("Int64").astype(str)),
                  matches.assign(team=matches["away_team"], opponent=matches["home_team"],
                                 score=matches["away_score"].astype("Int64").astype(str) + "-" + matches["home_score"].astype("Int64").astype(str))])
w = w.merge(side[["match_id", "team", "opponent", "score"]], on=["match_id", "team"], how="left")
rated = w["minutes_played"] >= cfg.MIN_MATCH_MINUTES
st.caption(f"{w['match_id'].nunique()} matches · {int(rated.sum())} performances with {cfg.MIN_MATCH_MINUTES}+ minutes. "
           "Match score: this game alone, ranked against every same-position performance of the season in all three "
           "leagues. Pre-match: his rating going into the game (last 5 shrunk toward last 20).")

view = w[rated]
if league != "All 3 leagues":
    view = view[view["league"] == league]
view = view[view["main_position"].isin(["DF", "MF", "FW"])] if pos == "All outfield" else view[view["main_position"] == pos]
attrs = GK if pos == "GK" else OUT

# ------------------------------------------------------------------ 1. best, worst, above and below himself
st.subheader("Top and flop of the week")
attr = st.selectbox("Attribute", attrs, index=attrs.index("Finishing") if "Finishing" in attrs else 0)
v = view.dropna(subset=[attr]).copy()
v["vs himself"] = v[attr] - v[f"pre {attr} (all)"]


def show(df):
    cols = {"player": "player", "team": "team", "opponent": "v", "score": "score", "league": "league",
            "minutes_played": "min", f"pre {attr}": "pre (league)", f"pre {attr} (all)": "pre (all)",
            attr: "match", "vs himself": "vs himself"}
    out = df[list(cols)].rename(columns=cols)
    for c in ["pre (league)", "pre (all)", "match"]:
        out[c] = out[c].map(lambda x: "–" if pd.isna(x) else f"{x:.0f}")
    for raw, lab in EVIDENCE.get(attr, []):
        out[lab] = df[raw].round(2).map(lambda x: "–" if pd.isna(x) else f"{x:g}")
    return out.reset_index(drop=True)


fmt = {"vs himself": "{:+.0f}"}
t1, t2, t3, t4 = st.tabs(["Best match score", "Worst match score", "Most above himself", "Most below himself"])
for tab, df in [(t1, v.sort_values(attr, ascending=False)), (t2, v.sort_values(attr)),
                (t3, v.sort_values("vs himself", ascending=False)), (t4, v.sort_values("vs himself"))]:
    with tab:
        st.dataframe(show(df.head(10)).style.format(fmt, na_rep="–")
                     .background_gradient(cmap="RdYlGn", subset=["vs himself"], vmin=-60, vmax=60),
                     use_container_width=True, hide_index=True)
if v.empty:
    st.info("Nobody in this selection has a score for this attribute this week.")

# ------------------------------------------------------------------ 2. one player's report
st.subheader("Player report")
cand = w[rated].sort_values("player")
cand.index = cand["match_id"].astype(str) + "-" + cand["player_id"].astype(str)      # stable keys for the pickers
if cand.empty:
    st.stop()
lab = lambda i: f"{cand.loc[i, 'player']} · {cand.loc[i, 'team']} v {cand.loc[i, 'opponent']} ({cand.loc[i, 'score']})"
default = next((i for i in cand.index if cand.loc[i, "player"] == "Erling Haaland"), cand.index[0])
c1, c2 = st.columns(2)
a_idx = c1.selectbox("Player", list(cand.index), index=list(cand.index).index(default), format_func=lab)
b_idx = c2.selectbox("Compare with (optional)", [None] + list(cand.index),
                     format_func=lambda i: "–" if i is None else lab(i))
a = cand.loc[a_idx]
p_attrs = GK if a["main_position"] == "GK" else OUT


def report_table(r):
    return pd.DataFrame({"pre-match (league)": [r[f"pre {x}"] for x in p_attrs],
                         "pre-match (all)": [r[f"pre {x} (all)"] for x in p_attrs],
                         "match score": [r[x] for x in p_attrs]}, index=p_attrs).assign(
        **{"vs himself": lambda d: d["match score"] - d["pre-match (all)"]})


ta = report_table(a)
fig = go.Figure()
fig.add_bar(x=p_attrs, y=ta["pre-match (all)"], name="pre-match rating (all leagues)", marker_color=GREY)
fig.add_bar(x=p_attrs, y=ta["match score"], name=f"{a['player']}: match score", marker_color=HOME)
if b_idx is not None:
    b = cand.loc[b_idx]
    tb = report_table(b)
    fig.add_bar(x=p_attrs, y=tb["match score"], name=f"{b['player']}: match score", marker_color=AWAY)
fig.add_hline(y=50, line=dict(color="#999", dash="dash"))
fig.update_layout(barmode="group", height=380, yaxis=dict(range=[0, 100], title="1-99"),
                  legend=dict(orientation="h", y=-0.25), margin=dict(l=10, r=10, t=10, b=10))
st.plotly_chart(fig, use_container_width=True)

cols = st.columns(2 if b_idx is not None else 1)
for col, r, t in [(cols[0], a, ta)] + ([(cols[1], cand.loc[b_idx], report_table(cand.loc[b_idx]))] if b_idx is not None else []):
    with col:
        st.markdown(f"**{r['player']}** ({r['team']} v {r['opponent']}, {r['score']}, {int(r['minutes_played'])} min)")
        st.dataframe(t.style.format("{:.0f}", na_rep="–").format("{:+.0f}", subset=["vs himself"], na_rep="–")
                     .background_gradient(cmap="RdYlGn", subset=["vs himself"], vmin=-60, vmax=60),
                     use_container_width=True)
        # what he did vs what his form said he would do in these minutes
        exp = []
        for raw, (stat, name) in EXPECT.items():
            if raw in r and pd.notna(r.get(f"pre stat_{stat}")):
                exp.append({"stat": name, "expected from his form": r[f"pre stat_{stat}"] * r["minutes_played"] / 90,
                            "actual": r[raw]})
        if pd.notna(r.get("raw_big_chances")) and r["raw_big_chances"] > 0:
            conv = r.get("pre stat_finishing_adj")
            exp.append({"stat": "big chances scored", "expected from his form":
                        (conv / 100 * r["raw_big_chances"]) if pd.notna(conv) else np.nan,
                        "actual": r["raw_goals_bc"]})
        if exp:
            e = pd.DataFrame(exp).set_index("stat")
            e["difference"] = e["actual"] - e["expected from his form"]
            st.dataframe(e.style.format("{:.2f}", na_rep="–").format("{:+.2f}", subset=["difference"], na_rep="–"),
                         use_container_width=True)
st.caption("Expected from his form = his per-90 numbers going into the match × the minutes he played. "
           "Big chances scored: his conversion rate going in × the big chances he had.")

# ------------------------------------------------------------------ 3. how the team model did
st.subheader("How the team model did this week")
past = state["past"].copy()
past["week"] = past["kickoff_utc"].dt.tz_localize(None).dt.to_period("W-THU").astype(str)
pw = past[past["week"] == week]
if league != "All 3 leagues":
    pw = pw[pw["league"] == league]
if pw.empty:
    st.info("No walk-forward predictions for this week (only the last two seasons are kept).")
else:
    hh = pw[pw["is_home"] == 1].set_index("match_id")
    aa = pw[pw["is_home"] == 0].set_index("match_id").loc[hh.index]
    out = []
    for t in state["models"]:
        pdiff, adiff = hh[f"{t}|pred"] - aa[f"{t}|pred"], hh[f"{t}|actual"] - aa[f"{t}|actual"]
        dec = adiff != 0
        out.append({"stat": t.replace("_", " "), "matches": len(hh),
                    "picked the team with more": f"{(np.sign(pdiff[dec]) == np.sign(adiff[dec])).mean():.0%}" if dec.any() else "–",
                    "avg error per team": round((pw[f"{t}|pred"] - pw[f"{t}|actual"]).abs().mean(), 2)})
    st.dataframe(pd.DataFrame(out).set_index("stat"), use_container_width=True)
    st.caption("Predictions made before kickoff by a model trained only on earlier weeks. "
               "Past Match Check has every match in detail.")
