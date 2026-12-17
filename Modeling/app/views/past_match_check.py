# A tab of the app: run by sections/*.py with `state` already defined.
"""What the model said BEFORE kickoff (walk-forward: trained only on earlier matches) vs what happened."""
import numpy as np
import pandas as pd
import streamlit as st

from common import A, get_state

state = get_state()

st.caption("Every prediction here was made by a model trained only on matches before that week, "
           "the same way the app predicts upcoming games.")

past = state["past"]
league = st.selectbox("League", A.leagues(state))
past = past[past["league"] == league]
targets = list(state["models"])
c1, c2, c3 = st.columns([1, 1, 3])
season = c1.selectbox("Season", sorted(past["season"].unique(), reverse=True))
ps = past[past["season"] == season]
md = c2.selectbox("Matchday", sorted(ps["matchday"].unique(), reverse=True))
games = ps[(ps["matchday"] == md) & (ps["is_home"] == 1)].sort_values("kickoff_utc")
labels = {r.match_id: f"{r.team} v {r.opponent}  ({r.kickoff_utc:%d %b})" for r in games.itertuples()}
mid = c3.selectbox("Match", list(labels), format_func=labels.get)

h = ps[(ps["match_id"] == mid) & (ps["is_home"] == 1)].iloc[0]
a = ps[(ps["match_id"] == mid) & (ps["is_home"] == 0)].iloc[0]
rows = []
for t in targets:
    ph, pa, ah, aa = h[f"{t}|pred"], a[f"{t}|pred"], h[f"{t}|actual"], a[f"{t}|actual"]
    pick = h["team"] if ph > pa else a["team"]
    real = "level" if ah == aa else (h["team"] if ah > aa else a["team"])
    rows.append({"Stat": A.TARGET_NAMES[t], f"{h['team']} pred": round(ph, 1), f"{h['team']} actual": ah,
                 f"{a['team']} pred": round(pa, 1), f"{a['team']} actual": aa,
                 "predicted more": pick, "actually more": real,
                 "right side?": "–" if real == "level" else ("✅" if pick == real else "❌"),
                 "total pred": round(ph + pa, 1), "total actual": ah + aa})
st.subheader(f"{h['team']} v {a['team']}" + (f"  ·  referee {h['referee']}" if pd.notna(h["referee"]) else ""))
st.dataframe(pd.DataFrame(rows).set_index("Stat"), use_container_width=True)

# ------------------------------------------------------------------ the whole season
st.subheader(f"Whole of {season}: how often the model got the side right")
hh = ps[ps["is_home"] == 1].set_index("match_id")
aa = ps[ps["is_home"] == 0].set_index("match_id").loc[hh.index]
summary = []
for t in targets:
    pd_ = hh[f"{t}|pred"] - aa[f"{t}|pred"]
    ad = hh[f"{t}|actual"] - aa[f"{t}|actual"]
    decided = ad != 0
    tot_err = ((hh[f"{t}|pred"] + aa[f"{t}|pred"]) - (hh[f"{t}|actual"] + aa[f"{t}|actual"])).abs()
    summary.append({"Stat": A.TARGET_NAMES[t], "matches": len(hh),
                    "right side (ties left out)": f"{(np.sign(pd_[decided]) == np.sign(ad[decided])).mean():.0%}",
                    "avg error per team": round((ps[f"{t}|pred"] - ps[f"{t}|actual"]).abs().mean(), 2),
                    "avg error on match total": round(tot_err.mean(), 2)})
st.dataframe(pd.DataFrame(summary).set_index("Stat"), use_container_width=True)
st.caption(f"{season}: " + ("one model per week." if season == state["current_season"]
                            else "models retrained every 4 weeks."))

# ------------------------------------------------------------------ over / under: did the chances come true?
st.subheader(f"Over / under chances in {season}: did they come true?")
import plotly.graph_objects as go                                           # noqa: E402

c1, c2 = st.columns([1, 1])
stat = c1.selectbox("Stat", targets, format_func=A.TARGET_NAMES.get, key="cal_stat")
kind = c2.radio("Lines on", ["Each team", "Match total"], horizontal=True, key="cal_kind")
ou = A.ou_params(state)                                   # the same corrected predictions the over/under tool uses
pa = ou["past_adj"]
pa = pa[(pa["league"] == league) & (pa["season"] == season)]
h2 = pa[pa["is_home"] == 1].set_index("match_id")
a2 = pa[pa["is_home"] == 0].set_index("match_id").loc[h2.index]
if kind == "Each team":
    y, mu, k = pa[f"{stat}|actual"].to_numpy(float), pa[f"{stat}|pred"].to_numpy(float), ou["k"][stat]
else:
    y = (h2[f"{stat}|actual"] + a2[f"{stat}|actual"]).to_numpy(float)
    mu = (h2[f"{stat}|pred"] + a2[f"{stat}|pred"]).to_numpy(float)
    k = ou["k_total"][stat]
# the usual lines for this stat: X.5 lines around the middle of what happens
lines = np.unique(np.floor(np.quantile(y, [0.2, 0.35, 0.5, 0.65, 0.8])) + 0.5)
P = np.concatenate([[A.prob_over_under(m, k, L)[0] for m in mu] for L in lines])
O = np.concatenate([(y > L) for L in lines]).astype(float)
cal = (pd.DataFrame({"p": P, "o": O, "bin": pd.cut(P, np.linspace(0, 1, 11))})
       .groupby("bin", observed=True).agg(said=("p", "mean"), happened=("o", "mean"), n=("o", "size")))
fig = go.Figure()
fig.add_scatter(x=[0, 100], y=[0, 100], mode="lines", line=dict(color="#888", dash="dot"), name="perfect")
fig.add_scatter(x=cal["said"] * 100, y=cal["happened"] * 100, mode="lines+markers", name="our model",
                marker=dict(size=np.clip(cal["n"] / cal["n"].max() * 22, 6, 22)), customdata=cal["n"],
                hovertemplate="said %{x:.0f}% → happened %{y:.0f}% (%{customdata} bets)<extra></extra>")
fig.update_layout(height=380, xaxis=dict(title="chance the model gave (%)", range=[0, 100]),
                  yaxis=dict(title="how often it happened (%)", range=[0, 100]),
                  margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", y=-0.2))
c1, c2 = st.columns([1.3, 1])
c1.plotly_chart(fig, use_container_width=True)
gap = (cal["said"] - cal["happened"]).abs().mul(cal["n"]).sum() / cal["n"].sum() * 100
c2.metric("Average gap between chance and reality", f"{gap:.1f} points")
c2.markdown(f"Every {league} {('team' if kind == 'Each team' else 'match')} of {season}, over these lines: "
            + ", ".join(f"{L:g}" for L in lines) + f" ({len(P):,} bets in all).")
c2.caption("Chances as the over/under tool gives them: each prediction corrected for the season's drift so far "
           "(earlier weeks only). On the dotted line = 'a 70% chance' happened 70% of the time. Above it = the model was too cautious, "
           "below = too confident.")
