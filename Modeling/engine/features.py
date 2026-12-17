"""Put everything together: one row per team per match, 'us' vs 'them', all known before kickoff.

Feature groups (prefix -> meaning):
  is_home
  style_*        our style z-scores (how we usually play, compared with the league right now)
  opp_style_*    the opponent's style z-scores (incl. what kind of defence they play / what they allow)
  level_*        our blended raw levels for each target (e.g. shots we usually take)
  opp_level_*    what the opponent usually allows (e.g. shots it usually concedes)
  xi_*           our starting XI: unit averages of the attribute ratings + unit sizes
  opp_xi_*       the opponent's starting XI
  mu_*           matchups: our unit's attribute minus their unit's attribute
  ref_*          the referee's card and foul averages
  tbl_*, opp_tbl_*        table before kickoff: position, points, gaps, share of season left
  chance_*, swing_*        simulated chance of title / top 4 / top 6 / bottom 3, and how much this match moves it
  form10_*                 wins, draws, losses, points per game in the last 10 matches of this season
  in_<league>    which league the match is in (1/0; the Premier League is the reference = all zeros)
  league_*       the league's average this season so far (optional: feature_sets(..., league=True))
  team_*, opp_team_*   team-name dummies (only in the 'names' comparison model)
"""
import numpy as np
import pandas as pd

from . import config as cfg
from . import data, player_form, possession, referees, table_context, team_style

UNITS = ["GK", "DF", "MF", "FW"]
ROLE_UNIT = {"Striker": "FW", "Winger": "FW", "Centre-back": "DF", "Full-back": "DF"}
ALL_ATTRS = list(cfg.OUTFIELD_ATTRIBUTES) + list(cfg.GK_ATTRIBUTES)


# ------------------------------------------------------------------ starting XI -> unit averages
def lineup_table(xi):
    """xi: one row per starting player with match_id, team, main_position, role and attribute ratings.
    Returns one row per (match_id, team) with the average of every attribute for every unit and role."""
    xi = xi.copy()
    attrs = [a for a in ALL_ATTRS if a in xi.columns]
    # no rating (new player / too few minutes): treat as an average player of his position
    for a in cfg.OUTFIELD_ATTRIBUTES:
        xi.loc[xi["main_position"] != "GK", a] = xi.loc[xi["main_position"] != "GK", a].fillna(50)
    for a in cfg.GK_ATTRIBUTES:
        xi.loc[xi["main_position"] == "GK", a] = xi.loc[xi["main_position"] == "GK", a].fillna(50)

    keys = ["match_id", "team"]
    parts = []
    for col in ["main_position", "role"]:
        g = xi.groupby(keys + [col])[attrs].mean().unstack(col)
        g.columns = [f"{grp}|{a}" for a, grp in g.columns]
        parts.append(g)
    t = pd.concat(parts, axis=1)
    counts = xi.groupby(keys + ["main_position"]).size().unstack(fill_value=0)
    for u in ["DF", "MF", "FW"]:
        t[f"n_{u}"] = counts[u] if u in counts else 0
    t["new_share"] = 1 - xi.groupby(keys)["has_history"].mean()
    return t


def _unit_value(L, group, attr):
    """Average attribute of a unit or role; a role nobody plays falls back to its unit, then to 50."""
    col = f"{group}|{attr}"
    v = L[col] if col in L else pd.Series(np.nan, index=L.index)
    if group in ROLE_UNIT:
        fb = f"{ROLE_UNIT[group]}|{attr}"
        if fb in L:
            v = v.fillna(L[fb])
    return v.fillna(50)


def xi_features(L):
    """Unit-average features (UNIT_ATTRIBUTES) + unit sizes + share of players without a rating."""
    out = pd.DataFrame(index=L.index)
    for unit, attrs in cfg.UNIT_ATTRIBUTES.items():
        for a in attrs:
            out[f"xi_{unit}_{a}"] = _unit_value(L, unit, a)
    for c in ["n_DF", "n_MF", "n_FW", "new_share"]:
        out[f"xi_{c}"] = L[c]
    return out


# ------------------------------------------------------------------ assemble rows
def assemble(pairs, style, L, refs):
    """pairs: one row per team per match with match_id, season, team, opponent, is_home (+ targets).
    Returns the feature table (same rows) and the dict of feature groups."""
    rows = pairs.copy()
    s = style.set_index(["match_id", "team"])
    style_cols = [c for c in s.columns if c.startswith("style_")]
    level_for = [f"level_{v}" for v in cfg.LEVEL_FOR.values()]
    level_against = [f"level_{v}" for v in cfg.LEVEL_AGAINST.values()]

    own = s[style_cols + level_for + ["games_before"]]
    opp = s[style_cols + level_against + ["games_before"]].add_prefix("opp_")
    rows = rows.join(own, on=["match_id", "team"]).join(opp.rename_axis(["match_id", "opponent"]),
                                                       on=["match_id", "opponent"])

    X = xi_features(L)
    rows = rows.join(X, on=["match_id", "team"])
    rows = rows.join(X.add_prefix("opp_").rename_axis(["match_id", "opponent"]), on=["match_id", "opponent"])

    # matchups: ours - theirs
    mu_cols = []
    for name, ours_g, ours_a, their_g, their_a in cfg.MATCHUPS:
        ours = _unit_value(L, ours_g, ours_a).rename("o")
        theirs = _unit_value(L, their_g, their_a).rename("t").rename_axis(["match_id", "opponent"])
        rows[f"mu_{name}"] = (rows.join(ours, on=["match_id", "team"])["o"]
                              - rows.join(theirs, on=["match_id", "opponent"])["t"])
        mu_cols.append(f"mu_{name}")

    rows = rows.merge(refs[["match_id", "referee", "ref_cards_pg", "ref_fouls_pg"]], on="match_id", how="left")
    for c in ["ref_cards_pg", "ref_fouls_pg"]:
        rows[c] = rows[c].fillna(rows[c].mean())

    xi_cols = list(X.columns)
    groups = {
        "home":        ["is_home"],
        "style":       style_cols + [f"opp_{c}" for c in style_cols],
        "levels":      level_for + [f"opp_{c}" for c in level_against],
        "players":     xi_cols + [f"opp_{c}" for c in xi_cols],
        "matchups":    mu_cols,
        "referee":     ["ref_cards_pg", "ref_fouls_pg"],
    }
    return rows, groups


def add_league_dummies(rows):
    """in_la_liga, in_serie_a, ...: 1 when the match is in that league (the reference league has none)."""
    cols = []
    for lg in cfg.LEAGUES.values():
        if lg == cfg.REFERENCE_LEAGUE:
            continue
        c = "in_" + lg.lower().replace(" ", "_")
        rows[c] = (rows["league"] == lg).astype(int)
        cols.append(c)
    return rows, cols


def add_team_dummies(rows, teams=None):
    teams = sorted(set(rows["team"])) if teams is None else teams
    cols = {}
    for t in teams:
        key = t.replace(" ", "_").replace("&", "and")
        cols[f"team_{key}"] = (rows["team"] == t).astype(int)
        cols[f"opp_team_{key}"] = (rows["opponent"] == t).astype(int)
    d = pd.DataFrame(cols, index=rows.index)
    return pd.concat([rows, d], axis=1), list(d.columns)


# ------------------------------------------------------------------ table context
TABLE_OWN = ["tbl_position", "tbl_points", "tbl_points_diff", "tbl_position_diff", "tbl_season_left"]
TABLE_BOTH = ["tbl_position", "tbl_points"]
STAKES = [f"{k}_{s}" for k in ["chance", "swing"] for s in table_context.SPOTS]
FORM10 = ["form10_win", "form10_draw", "form10_loss", "form10_ppg", "form10_n"]


def add_table_context(rows, tbl):
    """Join the table-context features for us and for the opponent. Returns (rows, groups)."""
    t = tbl.set_index(["match_id", "team"])
    both = TABLE_BOTH + STAKES + FORM10
    rows = rows.join(t[TABLE_OWN + STAKES + FORM10], on=["match_id", "team"])
    rows = rows.join(t[both].add_prefix("opp_").rename_axis(["match_id", "opponent"]), on=["match_id", "opponent"])
    for c in ["form10_win", "form10_draw", "form10_loss", "form10_ppg"]:   # no match yet this season
        for col in [c, f"opp_{c}"]:
            rows[col] = rows[col].fillna(rows[col].mean())
    groups = {"table": TABLE_OWN + [f"opp_{c}" for c in TABLE_BOTH],
              "stakes": STAKES + [f"opp_{c}" for c in STAKES],
              "form10": FORM10 + [f"opp_{c}" for c in FORM10]}

    # variants: stakes only where they matter.  played = share of the season already played (0 -> 1)
    played = 1 - rows["tbl_season_left"]
    stakes_all = groups["stakes"]
    swings = [c for c in stakes_all if "swing_" in c]
    for c in stakes_all:
        rows[f"w_{c}"] = rows[c] * played
    groups["swing"] = swings                                       # swing columns only, as they are
    groups["swing_w"] = [f"w_{c}" for c in swings]                 # swing x share of season played
    groups["stakes_w"] = [f"w_{c}" for c in stakes_all]            # chances and swings x share played
    return rows, groups


# ------------------------------------------------------------------ league level
def league_level(team_matches, matches):
    """Per match: its league's average per team per match of every target, from earlier matches of the
    same league and season, shrunk toward that league's last-season average with K_LEAGUE team-matches of weight.
    It tells the model 'this season is more (or less) open than usual'. Returns match_id + league_<target>."""
    if "league" not in matches:
        return _league_level_one(team_matches, matches)
    return pd.concat([_league_level_one(team_matches[team_matches["league"] == lg], matches[matches["league"] == lg])
                      for lg in matches["league"].unique()], ignore_index=True)


def _league_level_one(team_matches, matches):
    names = list(cfg.TARGETS)
    cols = [cfg.TARGETS[t] for t in names]
    seasons = sorted(matches["season"].unique())
    full = team_matches.groupby("season")[cols].mean()
    out = []
    for i, season in enumerate(seasons):
        prev = full.loc[seasons[i - 1]].to_numpy() if i > 0 and seasons[i - 1] in full.index else None
        tm = team_matches[team_matches["season"] == season]
        n, tot = 0, np.zeros(len(cols))
        sm = matches[matches["season"] == season]
        for day, d in sm.groupby(sm["kickoff_utc"].dt.normalize(), sort=True):
            if prev is None:
                val = tot / n if n else np.full(len(cols), np.nan)
            else:
                val = (tot + cfg.K_LEAGUE * prev) / (n + cfg.K_LEAGUE)
            for mid in d["match_id"]:
                out.append({"match_id": mid, **{f"league_{t}": v for t, v in zip(names, val)}})
            played = tm[tm["kickoff_utc"].dt.normalize() == day]
            n += len(played)
            tot += played[cols].sum().to_numpy()
    return pd.DataFrame(out)


# ------------------------------------------------------------------ one call to build everything
def build_dataset(verbose=True):
    """Load the database, build all pre-match features and return (rows, groups, parts).

    rows   : one row per team per played match: keys, targets and every feature
    groups : {group name: [feature columns]} (see the module docstring)
    parts  : the intermediate tables (style, player form, lineups, referees) for inspection and the app
    """
    matches = data.load_matches()
    tm = data.load_team_matches()
    pm = data.load_player_matches()
    if verbose:
        print(f"team-match rows: {len(tm):,} | player appearances: {len(pm):,}")
        print("matches per league:", tm.groupby("league")["match_id"].nunique().to_dict())

    df, roles = player_form.prepare_players(pm, verbose=verbose)
    if cfg.PADJ_MODEL:
        df = possession.adjust(df, tm)
    pf = player_form.player_form(df)
    L = lineup_table(pf[pf["is_starter"] == 1])
    style = team_style.style_features(tm, matches)
    refs = referees.referee_features(tm, matches)

    keys = ["match_id", "league", "season", "matchday", "kickoff_utc", "team", "opponent", "is_home"]
    targets = list(cfg.TARGETS.values())
    rows, groups = assemble(tm[keys + targets], style, L, refs)
    rows, name_cols = add_team_dummies(rows)
    groups["team_names"] = name_cols
    rows, league_cols = add_league_dummies(rows)
    groups["league_id"] = league_cols
    if verbose:
        print("simulating the rest of every season before each match day ...")
    tbl = table_context.table_features(matches, style)
    rows, tgroups = add_table_context(rows, tbl)
    groups.update(tgroups)
    league = league_level(tm, matches)
    rows = rows.merge(league, on="match_id", how="left")
    groups["league"] = [c for c in league.columns if c != "match_id"]

    # 2023/24 has no 2022/23 to lean on: drop rows where a team has too few earlier matches
    first = rows["season"] == rows["season"].min()
    thin = (rows["games_before"] < cfg.MIN_TEAM_HISTORY) | (rows["opp_games_before"] < cfg.MIN_TEAM_HISTORY)
    rows = rows[~(first & thin)].reset_index(drop=True)
    if verbose:
        print(f"modelling rows: {len(rows):,} (dropped {int((first & thin).sum())} early 2023/24 rows)")
    parts = dict(matches=matches, team_matches=tm, league=league, player_df=df, roles=roles, player_form=pf,
                 lineups=L, style=style, referees=refs, table=tbl)
    return rows, groups, parts
