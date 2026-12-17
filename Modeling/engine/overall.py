"""Season-to-date Overall ratings, built with YOUR Player EDA method (player_ratings.build_ratings).

Two scopes:
  "league"   : each league on its own (percentiles among that league's players)  -> what you had in the EDA
  "European" : the three leagues pooled (percentiles among all of them), so a 70 means the same everywhere

For every season we build the ratings twice: with every match up to the end of each league's latest round, and
with every match before that round started, so the app can show what the latest game did to them.
The 25%-of-minutes rule uses each league's OWN number of completed rounds.
"""
import numpy as np
import pandas as pd

from . import config as cfg
from .player_form import pr          # your player_ratings module

BANDS = [(0, 40, "Playing for their health"), (40, 60, "Average"), (60, 70, "Decent"),
         (70, 80, "Good"), (80, 90, "Great"), (90, 101, "Elite")]
BAND_NAMES = [b[2] for b in BANDS]
CHANGE_POINTS = 3            # +3 or more = improved, -3 or less = got worse
ATTRIBUTES = {"FW": list(pr.ATT_ATTRIBUTES), "MF": list(pr.MID_ATTRIBUTES),
              "DF": list(pr.DEF_ATTRIBUTES), "GK": list(pr.GK_ATTRIBUTES)}


def band(x):
    x = pd.Series(x, dtype="float")
    return pd.cut(x, [b[0] for b in BANDS] + [101], right=False, labels=BAND_NAMES).astype(object).where(x.notna())


def latest_rounds(s):
    """Per league: the latest round that is at least half played, its first and last kickoff, and how many rounds
    are complete. (Rearranged games, e.g. two of La Liga's matchday 23 played on 2 December, are not a round.)"""
    per = 10                                                   # matches in a round (20-team leagues)
    out = {}
    for lg, g in s.groupby("league"):
        g = g.drop_duplicates("match_id")
        med = g.groupby("matchday")["kickoff_utc"].transform("median")
        core = g[(g["kickoff_utc"] - med).abs() <= pd.Timedelta(days=4)]       # drop rearranged games
        md = core.groupby("matchday").agg(n=("match_id", "nunique"), start=("kickoff_utc", "min"),
                                          end=("kickoff_utc", "max"))
        done = md[md["n"] >= per / 2].sort_values("end")
        rnd = done.index[-1]
        out[lg] = dict(matchday=int(rnd), start=md.loc[rnd, "start"], end=md.loc[rnd, "end"], rounds=len(done))
    return out


def _rate(df, roles, cut):
    """Ratings from the matches in `cut` = {league: (last kickoff included, rounds complete)}, pooled."""
    parts, mins_needed = [], {}
    for lg, (until, rounds) in cut.items():
        if rounds < 1:
            continue
        parts.append(df[(df["league"] == lg) & (df["kickoff_utc"] <= until)])
        mins_needed[lg] = rounds * 90 * pr.MIN_SHARE
    if not parts:
        return pd.DataFrame()
    w = pd.concat(parts)
    mins = w.groupby("player_id")["minutes_played"].sum()
    lg_of = w.sort_values("kickoff_utc").groupby("player_id")["league"].last()      # where he plays now
    keep = mins.index[mins >= lg_of.map(mins_needed)]
    w = w[w["player_id"].isin(keep)]
    if w.empty:
        return pd.DataFrame()
    pos, _ = pr.build_ratings(w, roles, w["season"].iloc[0], 1, int(w["matchday"].max()), min_share=0, gk_min_share=0)
    pos["league"] = pos["player_id"].map(lg_of)
    return pos.drop(columns=["md_from", "md_to"])


def overall_tables(df, roles, verbose=True):
    """One long table: season, scope, moment ('now' / 'before'), player, team, league, position, role,
    minutes, Overall and the position attributes. Plus the latest round of each league per season."""
    out, rounds = [], {}
    for season, s in df.groupby("season"):
        lr = rounds[season] = latest_rounds(s)
        cuts = {"now": {lg: (r["end"], r["rounds"]) for lg, r in lr.items()},
                "before": {lg: (r["start"] - pd.Timedelta(seconds=1), r["rounds"] - 1) for lg, r in lr.items()}}
        for moment, cut in cuts.items():
            for lg in cut:                                              # each league on its own
                out.append(_rate(s, roles, {lg: cut[lg]}).assign(scope="league", moment=moment))
            out.append(_rate(s, roles, cut).assign(scope="European", moment=moment))   # the three together
        if verbose:
            print(f"  {season}: latest round " + ", ".join(f"{lg} {r['matchday']}" for lg, r in lr.items()))
    t = pd.concat(out, ignore_index=True)
    for c in ["Overall"] + sorted({a for v in ATTRIBUTES.values() for a in v}):
        t[c] = t[c].astype(float)
    return t, rounds


def latest_change(t, season, scope):
    """Overall now vs before the latest matchday, with the status the app shows."""
    s = t[(t["season"] == season) & (t["scope"] == scope)]
    now, before = s[s["moment"] == "now"], s[s["moment"] == "before"]
    keep = ["player_id", "player", "team", "league", "position", "role", "minutes_played", "Overall"]
    # per (player, league): a January move between leagues gives a player a rating in each league
    m = now[keep].merge(before[["player_id", "league", "minutes_played", "Overall"]], on=["player_id", "league"],
                        how="outer", suffixes=("", " before"))
    info = before.set_index(["player_id", "league"])[["player", "team", "position", "role"]]
    idx = m.set_index(["player_id", "league"]).index
    for c in info.columns:                                   # players who dropped out keep their names
        m[c] = m[c].fillna(pd.Series(info[c].reindex(idx).values, index=m.index))
    m["minutes in latest"] = m["minutes_played"].fillna(0) - m["minutes_played before"].fillna(0)
    m["change"] = m["Overall"] - m["Overall before"]
    m["band before"], m["band now"] = band(m["Overall before"]).values, band(m["Overall"]).values
    played = m["minutes in latest"] > 0
    m["status"] = np.select(
        [m["Overall before"].isna(), m["Overall"].isna(), ~played,
         m["change"] >= CHANGE_POINTS, m["change"] <= -CHANGE_POINTS],
        ["New (now has enough minutes)", "Dropped out (too few minutes)", "Didn't play",
         "Improved", "Got worse"], default="Maintained")
    m["moved band"] = np.where(m["band before"].notna() & m["band now"].notna() & (m["band before"] != m["band now"]),
                               m["band before"].astype(str) + " → " + m["band now"].astype(str), "")
    return m
