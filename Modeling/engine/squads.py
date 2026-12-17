"""Team squads from the season-to-date Overall ratings (engine/overall.py, your Player EDA method).

squad()      : every player who played for the team this season, his band, or 'Backup' if he has too few minutes
               (with his last earlier rating, if any, for reference)
depth()      : per role, how many Decent+ (60+) players against what a typical XI needs
line_ranks() : per line, each attribute averaged over the players (weighted by minutes), ranked among the league's teams
"""
import numpy as np
import pandas as pd

from . import overall as ov

LINES = {"GK": "Goalkeepers", "DF": "Defence", "MF": "Midfield", "FW": "Attack"}
# a typical XI: how many of each role start
SLOTS = {"Goalkeeper": 1, "Centre-back": 2, "Full-back": 2, "Central": 2, "Attacking": 1, "Winger": 2, "Striker": 1}
ROLE_LINE = {"Goalkeeper": "GK", "Centre-back": "DF", "Full-back": "DF", "Central": "MF", "Attacking": "MF",
             "Wide": "MF", "Winger": "FW", "Striker": "FW"}
ROLE_LABEL = {"Central": "Central midfielder", "Attacking": "Attacking midfielder", "Wide": "Wide midfielder"}
DECENT = 60
BACKUP = "Backup (too few minutes)"


def squad(hist, T, season, scope):
    """One row per player who played for the team in `season` (his latest team that season)."""
    h = hist[hist["season"] == season].sort_values("kickoff_utc")
    last_team = h.groupby("player_id")[["team", "league"]].last()
    mins = h.groupby(["player_id", "team"])["minutes_played"].sum()
    info = h.groupby("player_id")[["player", "main_position", "role"]].last()
    sq = last_team.join(info)
    sq["minutes"] = [mins.get((p, t), 0) for p, t in zip(sq.index, sq["team"])]
    sq["apps"] = h.groupby("player_id").size()
    sq = sq[sq["minutes"] > 0].reset_index()

    r = T[(T["season"] == season) & (T["scope"] == scope) & (T["moment"] == "now")]
    attrs = sorted({a for v in ov.ATTRIBUTES.values() for a in v})
    # a player rated in two leagues (January move): keep the rating of the league he plays in now
    r = r.merge(sq[["player_id", "league"]], on=["player_id", "league"]) if scope == "league" else r
    sq = sq.merge(r.drop_duplicates("player_id")[["player_id", "Overall"] + attrs], on="player_id", how="left")

    # backups: their latest earlier rating (any earlier season), for reference only
    prev = T[(T["season"] < season) & (T["scope"] == scope) & (T["moment"] == "now")].sort_values("season")
    prev = prev.groupby("player_id")[["Overall", "season"]].last()
    sq["last rating"] = sq["player_id"].map(prev["Overall"]).where(sq["Overall"].isna())
    sq["last rating season"] = sq["player_id"].map(prev["season"]).where(sq["last rating"].notna())

    sq["line"] = sq["main_position"].map(LINES)
    sq["role"] = sq["role"].fillna(sq["main_position"])
    sq["band"] = ov.band(sq["Overall"]).values
    sq.loc[sq["Overall"].isna(), "band"] = BACKUP
    sq.loc[sq["role"] == "Wide", "band"] = "Wide midfielder (not rated)"
    return sq


def depth(sq, team):
    """Per role of a typical XI: Decent+ players vs the slots, and who they are."""
    t = sq[sq["team"] == team]
    rows = []
    for role, need in SLOTS.items():
        p = t[t["role"] == role].sort_values(["Overall", "minutes"], ascending=False)
        ok = p[p["Overall"] >= DECENT]
        have = len(ok)
        status = ("Covered" if have >= 2 * need else "Starters, no cover" if have >= need
                  else "Hole" if have == 0 else "Short")
        names = [f"{r.player} ({r.Overall:.0f})" if pd.notna(r.Overall) else f"{r.player} (backup, {r.minutes:.0f}′)"
                 for r in p.itertuples()]
        rows.append({"line": LINES[ROLE_LINE[role]], "role": ROLE_LABEL.get(role, role), "slots": need,
                     "Decent+ players": have, "per slot": have / need, "status": status,
                     "players (best first)": ", ".join(names) if names else "–"})
    return pd.DataFrame(rows)


def line_ranks(sq):
    """Per team and line: each attribute averaged over the rated players (weighted by minutes), and its rank among
    the teams of the same league (1 = best) and among all teams (European)."""
    rated = sq[sq["Overall"].notna()]
    out = []
    for pos, attrs in ov.ATTRIBUTES.items():
        d = rated[rated["main_position"] == pos]
        for a in ["Overall"] + attrs:
            x = d.dropna(subset=[a])
            g = x.groupby(["team", "league"]).apply(lambda s: np.average(s[a], weights=s["minutes"]),
                                                    include_groups=False)
            out.append(g.rename("value").reset_index().assign(line=LINES[pos], attribute=a))
    t = pd.concat(out, ignore_index=True)
    grp = t.groupby(["line", "attribute", "league"])["value"]
    t["rank"] = grp.rank(ascending=False, method="min")
    t["of"] = grp.transform("size")
    all_ = t.groupby(["line", "attribute"])["value"]
    t["rank all"], t["of all"] = all_.rank(ascending=False, method="min"), all_.transform("size")
    return t
