"""Player ratings for any window of matchdays inside one season.

The same method as PlayerEDA_refactored.ipynb, packed into functions:

    import player_ratings as pr
    df = pd.read_csv("../Datasets/player_stats_per_match.csv")
    df, roles = pr.prepare(df)                                    # positions and roles, once, from all the data
    position, league = pr.build_ratings(df, roles, "2026/27", 3, 8)   # matchdays 3-8 of 2026/27
    position, league = pr.ratings_before(df, roles, "2026/27", 9, last_n=5)   # the 5 matchdays before matchday 9

`position`: one row per rated player, his position attributes and Overall (compared within his position/role).
`league`:   one row per rated outfield player, the 12 league-wide attributes "(all)" next to his "(position)" scores.
Every score is a percentile 1-99 among the players rated in that same window.
"""
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from sklearn.model_selection import GroupKFold, cross_val_score

# ------------------------------------------------------------------ settings
MIN_SHARE    = 0.25    # rated if he played at least 25% of the window's minutes
GK_MIN_SHARE = 0.25    # keepers: raise (e.g. 0.4) to drop short spells
K_FINISH     = 100     # finishing: add 100 "average" big chances to every record
K_PEN        = 10      # penalties: add 10 "average" penalties to every taker's record
KEEP_WIDE    = False   # wide midfielders are left out of the midfielder ratings

POSITION_GROUP = {
    "GK": "GK",
    "CB": "DF", "LB": "DF", "RB": "DF", "WB": "DF", "DF": "DF",
    "DM": "MF", "CM": "MF", "AM": "MF", "LM": "MF", "RM": "MF", "MF": "MF",
    "LW": "FW", "RW": "FW", "ST": "FW", "FW": "FW",
}
DETAILED = {"CB", "LB", "RB", "WB", "DM", "CM", "AM", "LM", "RM", "LW", "RW", "ST"}
MID_ROLE = {"DM": "Central", "CM": "Central", "AM": "Attacking", "LM": "Wide", "RM": "Wide"}
GK_COLS = ["saves", "saves_inside_box", "goals_conceded", "xgot_faced",
           "goals_prevented", "punches", "high_claims", "sweeper_actions"]
LOWER_IS_BETTER = {"fouls_90", "yellows_90"}

# ------------------------------------------------------------------ attributes and weights
ATT_ATTRIBUTES = {
    "Shooting":  ["npg_90", "npxg_90", "shots_90", "big_chances_90", "box_touches_90", "npxg_per_shot"],
    "Finishing": ["finishing_adj"],
    "Creating":  ["xa_90", "chances_created_90", "crosses_acc_90"],
    "Dribbling": ["dribbles_90", "fouled_90"],
    "Link-up":   ["touches_90", "pass_pct"],
    "Aerial":    ["aerials_won_90"],
    "Work rate": ["recoveries_90", "tackles_won_90"],
}
ATT_WEIGHTS = {
    "Striker": {"Shooting": 0.50, "Finishing": 0.15, "Aerial": 0.10, "Link-up": 0.10,
                "Creating": 0.05, "Work rate": 0.05, "Dribbling": 0.05},
    "Winger":  {"Creating": 0.35, "Shooting": 0.30, "Dribbling": 0.15, "Finishing": 0.10,
                "Work rate": 0.05, "Link-up": 0.05, "Aerial": 0.00},
}
MID_ATTRIBUTES = {
    "Creating":     ["xa_90", "chances_created_90", "assists_90"],
    "Progression":  ["final_third_passes_90", "long_balls_acc_90", "final_third_share"],
    "Control":      ["touches_90", "passes_90"],
    "Duels":        ["duel_win_pct"],
    "Goal threat":  ["npg_90", "npxg_90"],
    "Ball winning": ["tackles_won_90", "interceptions_90", "recoveries_90"],
    "Discipline":   ["fouls_90", "yellows_90"],
}
MID_WEIGHTS = {"Creating": 0.25, "Progression": 0.25, "Control": 0.15, "Duels": 0.15,
               "Goal threat": 0.10, "Ball winning": 0.05, "Discipline": 0.05}
DEF_ATTRIBUTES = {
    "Duels":       ["duel_win_pct", "aerial_win_pct", "ground_win_pct"],
    "Defending":   ["interceptions_90", "tackles_won_90", "blocks_90", "clearances_90"],
    "Progression": ["long_balls_acc_90", "final_third_passes_90", "final_third_share"],
    "Control":     ["touches_90", "passes_90"],
    "Creating":    ["xa_90", "chances_created_90", "crosses_acc_90"],
    "Goal threat": ["npg_90", "npxg_90"],
    "Discipline":  ["fouls_90", "yellows_90"],
}
DEF_WEIGHTS = {
    "Centre-back": {"Duels": 0.25, "Progression": 0.25, "Control": 0.15, "Defending": 0.15,
                    "Goal threat": 0.10, "Creating": 0.10, "Discipline": 0.00},
    "Full-back":   {"Duels": 0.30, "Defending": 0.20, "Progression": 0.15, "Creating": 0.15,
                    "Control": 0.10, "Goal threat": 0.05, "Discipline": 0.05},
}
GK_ATTRIBUTES = {
    "Shot stopping": ["goals_prevented_90", "save_pct"],
    "Distribution":  ["long_balls_acc_90", "long_ball_pct"],
    "Playing out":   ["passes_90", "touches_90"],
    "Claiming":      ["high_claims_90"],
    "Sweeping":      ["sweeper_90"],
}
GK_WEIGHTS = {"Shot stopping": 0.55, "Distribution": 0.25, "Playing out": 0.10,
              "Claiming": 0.05, "Sweeping": 0.05}
ALL_ATTRIBUTES = {
    "Shooting":     ["npg_90", "npxg_90", "shots_90", "box_touches_90"],
    "Finishing":    ["finishing_adj"],
    "Penalties":    ["penalty_adj"],
    "Creating":     ["xa_90", "chances_created_90", "assists_90", "crosses_acc_90"],
    "Dribbling":    ["dribbles_90", "fouled_90"],
    "Progression":  ["final_third_passes_90", "long_balls_acc_90", "final_third_share"],
    "Control":      ["touches_90", "passes_90", "pass_pct"],
    "Duels":        ["duel_win_pct", "ground_win_pct"],
    "Aerial":       ["aerials_won_90", "aerial_win_pct"],
    "Defending":    ["interceptions_90", "blocks_90", "clearances_90"],
    "Ball winning": ["tackles_won_90", "recoveries_90"],
    "Discipline":   ["fouls_90", "yellows_90"],
}
ATT_GROUP, MID_GROUP, DEF_GROUP, GK_GROUP, ALL_GROUP = ("season", "role"), ("season",), ("season", "role"), ("season",), ("season",)

ATT_STYLE = ["touches", "touches_opp_box", "crosses_accurate", "dribbles_succeeded", "aerial_duels_won",
             "chances_created", "offsides", "shots_total", "recoveries", "passes_final_third", "xa", "npxg"]
MID_STYLE = ["touches", "touches_opp_box", "passes_total", "passes_final_third", "long_balls_accurate",
             "crosses_accurate", "dribbles_succeeded", "chances_created", "xa", "npxg", "shots_total",
             "tackles_won", "interceptions", "recoveries", "aerial_duels_won", "clearances", "was_fouled"]
DEF_STYLE = ["touches", "touches_opp_box", "crosses_accurate", "dribbles_succeeded", "aerial_duels_won",
             "chances_created", "clearances", "headed_clearances", "blocks", "passes_final_third", "xa", "recoveries"]


# ------------------------------------------------------------------ shared helpers
def rate(data, col, group=("season", "role"), higher_is_better=True):
    """Percentile 1-99 inside each group. 90 = better than about 90% of the group."""
    pct = data.groupby(list(group))[col].rank(pct=True, ascending=higher_is_better) * 100
    return pct.round().clip(1, 99).astype("Int64")


def rate_attributes(data, attributes, group, lower_is_better=()):
    """Rate each stat, average the stats of every attribute, then rate that average again (back to 1-99)."""
    for stats in attributes.values():
        for stat in stats:
            data[f"{stat}_rating"] = rate(data, stat, group, higher_is_better=stat not in lower_is_better)
    for attr, stats in attributes.items():
        data[f"{attr}_score"] = data[[f"{s}_rating" for s in stats]].astype(float).mean(axis=1)
        data[attr] = rate(data, f"{attr}_score", group)
    return data


def add_overall(data, weights, group):
    """Weighted sum of the attributes, rated 1-99. `weights` is {attribute: w} or {role: {attribute: w}}."""
    by_role = weights if all(isinstance(w, dict) for w in weights.values()) else {None: weights}
    data["overall_score"] = np.nan
    for role, w in by_role.items():
        rows = data.index if role is None else data.index[data["role"] == role]
        data.loc[rows, "overall_score"] = sum(data.loc[rows, a].astype(float) * x for a, x in w.items())
    data["Overall"] = rate(data, "overall_score", group)
    return data


def add_fixed_columns(d):
    """Work-arounds for the data gaps (see the notebook's data notes)."""
    d = d.copy()
    d["big_chances"] = d["goals"] + d["big_chances_missed"]
    d["goals_bc"]    = d["goals"].where(d["big_chances"].notna())
    d["pens_taken"]  = d["penalty_goals"] + d["penalties_missed"]
    d["aerial_tot"] = d["aerial_duels_total"].fillna(d["duels_won"] + d["duels_lost"] - d["ground_duels_total"])
    d["ground_tot"] = d["ground_duels_total"].fillna(d["duels_won"] + d["duels_lost"] - d["aerial_duels_total"])
    d["aerial_won_ok"] = d["aerial_duels_won"].where(d["aerial_tot"].notna())
    d["ground_won_ok"] = d["ground_duels_won"].where(d["ground_tot"].notna())
    both = d["passes_accurate"].notna() & d["passes_total"].notna()
    d["pass_acc_ok"], d["pass_tot_ok"] = d["passes_accurate"].where(both), d["passes_total"].where(both)
    both = d["passes_final_third"].notna() & d["passes_accurate"].notna()
    d["ft_ok"], d["pa_ok"] = d["passes_final_third"].where(both), d["passes_accurate"].where(both)
    return d


def season_totals(d, sum_cols):
    """One row per player-season: summed stats, his main team and his average FotMob rating."""
    t = (d.groupby(["season", "player_id", "player", "role"])[sum_cols]
          .sum(min_count=1).reset_index())
    extra = d.groupby(["season", "player_id"]).agg(team=("team", lambda s: s.mode().iloc[0]),
                                                   avg_rating=("rating", "mean"))
    return t.merge(extra, on=["season", "player_id"], how="left")


def add_per90(t, per90):
    """per90 = {new column: summed column}."""
    p90 = t["minutes_played"] / 90
    for new, col in per90.items():
        t[new] = t[col] / p90
    return t


def add_rates(t):
    """Percentages, each built only when the table has its columns."""
    has = lambda *c: set(c) <= set(t.columns)
    if has("pass_acc_ok", "pass_tot_ok"):
        t["pass_pct"] = t["pass_acc_ok"] / t["pass_tot_ok"] * 100
    if has("ft_ok", "pa_ok"):
        t["final_third_share"] = t["ft_ok"] / t["pa_ok"] * 100
    if has("duels_won", "duels_lost"):
        t["duel_win_pct"] = t["duels_won"] / (t["duels_won"] + t["duels_lost"]) * 100
    if has("aerial_won_ok", "aerial_tot"):
        t["aerial_win_pct"] = t["aerial_won_ok"] / t["aerial_tot"] * 100
    if has("ground_won_ok", "ground_tot"):
        t["ground_win_pct"] = t["ground_won_ok"] / t["ground_tot"] * 100
    return t.replace([np.inf, -np.inf], np.nan)


def _shrunk(made, attempts, group_keys, k, empty_when_none=True):
    """made/attempts pulled toward the group average with k average attempts.
    empty_when_none: no attempts -> empty (league-wide); otherwise he gets the average (attackers)."""
    g = pd.DataFrame({"m": made, "a": attempts}).groupby(group_keys)
    avg = g["m"].transform("sum") / g["a"].transform("sum").replace(0, np.nan)
    value = (made.fillna(0) + k * avg) / (attempts.fillna(0) + k) * 100
    return value.where(attempts > 0) if empty_when_none else value


# ------------------------------------------------------------------ positions and roles (once, from all the data)
def _style_table(d, cols, eligible):
    """Per-90 style numbers per player-season, as z-scores against the eligible players of that season."""
    st = d.groupby(["season", "player_id"])[["minutes_played"] + cols].sum().reset_index()
    st = st[st["minutes_played"] > 0]
    feats = []
    for c in cols:
        st[c + "_90"] = st[c] / st["minutes_played"] * 90
        feats.append(c + "_90")
    if {"touches", "touches_opp_box"} <= set(cols):
        st["box_share"] = (st["touches_opp_box"] / st["touches"]).fillna(0)
        feats.append("box_share")
    st["eligible"] = [(s, p) in eligible for s, p in zip(st["season"], st["player_id"])]
    # z-scores use the average and spread of the eligible players only, so tiny cameos don't distort them
    mean = st[st["eligible"]].groupby("season")[feats].mean()
    std = st[st["eligible"]].groupby("season")[feats].std()
    st[feats] = (st[feats].to_numpy() - mean.reindex(st["season"]).to_numpy()) / std.reindex(st["season"]).to_numpy()
    st[feats] = st[feats].replace([np.inf, -np.inf], np.nan).fillna(0).clip(-6, 6)   # cameo extremes capped
    return st, feats


def _fill_roles(style, feats, known_role, model, label, verbose):
    """Train on eligible players with a known role (checked on unseen players), then label the others
    with the role of highest probability, averaged over all their seasons and weighted by minutes."""
    style = style.assign(role_known=style["player_id"].map(known_role))
    train = style[style["eligible"] & style["role_known"].notna()]
    if verbose:
        acc = cross_val_score(model, train[feats], train["role_known"],
                              cv=GroupKFold(n_splits=5), groups=train["player_id"])
        print(f"{label}: {known_role.size} players with a known role | "
              f"model accuracy on unseen players {acc.mean():.1%}")
    model.fit(train[feats], train["role_known"])
    unknown = style[style["role_known"].isna()]
    if unknown.empty:
        return known_role
    proba = pd.DataFrame(model.predict_proba(unknown[feats]), columns=model.classes_, index=unknown.index)
    weighted = proba.mul(unknown["minutes_played"], axis=0).groupby(unknown["player_id"]).sum()
    return pd.concat([known_role, weighted.idxmax(axis=1)])


def prepare(df, min_share=MIN_SHARE, verbose=True):
    """Add each player's main position (GK/DF/MF/FW) and work out every player's role from ALL the data.
    Returns (df with position_group and main_position, roles: Series player_id -> role)."""
    df = df.drop(columns=["position_group", "main_position"], errors="ignore").copy()
    df["position_group"] = df["position"].map(POSITION_GROUP)
    mode_group = (df.dropna(subset=["position_group"])
                    .groupby("player_id")["position_group"].agg(lambda s: s.mode().iloc[0]))
    df["position_group"] = df["position_group"].fillna(df["player_id"].map(mode_group))
    main_position = (df.groupby("player_id")["position_group"]
                       .agg(lambda s: s.mode().iloc[0] if s.notna().any() else np.nan)
                       .rename("main_position"))
    df = df.merge(main_position, on="player_id", how="left")

    detailed_seasons = [s for s, g in df.groupby("season") if g["position"].isin(DETAILED).mean() > 0.3]
    if verbose:
        print("Seasons with detailed positions:", detailed_seasons)
    hist = df[df["season"].isin(detailed_seasons)]

    # players who train the role models: at least min_share of a full season
    league_minutes = df.groupby("season")["matchday"].max() * 90
    pm = df.groupby(["season", "player_id"])["minutes_played"].sum().reset_index()
    eligible = set(map(tuple, pm.loc[pm["minutes_played"] >= pm["season"].map(league_minutes) * min_share,
                                     ["season", "player_id"]].to_numpy()))

    # known roles from detailed positions
    c = (pd.DataFrame({"player_id": hist["player_id"],
                       "wide": hist["position"].isin(["LW", "RW", "LM", "RM"]),
                       "central": hist["position"].isin(["FW", "ST"])})
           .groupby("player_id")[["wide", "central"]].sum())
    c = c[(c["wide"] + c["central"]) > 0]
    known_att = pd.Series(np.where(c["wide"] / (c["wide"] + c["central"]) >= 0.5, "Winger", "Striker"), index=c.index)
    h = hist[hist["position"].isin(MID_ROLE)]
    known_mid = h.assign(r=h["position"].map(MID_ROLE)).groupby("player_id")["r"].agg(lambda s: s.mode().iloc[0])
    h = hist[hist["position"].isin(["CB", "LB", "RB", "WB"])]
    known_def = (h.assign(r=np.where(h["position"] == "CB", "Centre-back", "Full-back"))
                  .groupby("player_id")["r"].agg(lambda s: s.mode().iloc[0]))

    roles = []
    for group, known, cols, model, label in [
            ("FW", known_att, ATT_STYLE, make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000)), "Attackers"),
            ("MF", known_mid, MID_STYLE, make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=15)), "Midfielders"),
            ("DF", known_def, DEF_STYLE, make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000)), "Defenders")]:
        d = df[df["main_position"] == group]
        known = known.reindex(d["player_id"].unique()).dropna()
        style, feats = _style_table(d, cols, eligible)
        roles.append(_fill_roles(style, feats, known, model, label, verbose))
    gk_ids = df.loc[df["main_position"] == "GK", "player_id"].unique()
    roles.append(pd.Series("Goalkeeper", index=gk_ids))
    roles = pd.concat(roles)
    roles = roles[~roles.index.duplicated()].rename("role")
    roles.index.name = "player_id"
    return df, roles


# ------------------------------------------------------------------ the four position groups
def _attackers(d, k_finish):
    att = add_fixed_columns(d)
    t = season_totals(att, [
        "minutes_played", "goals", "penalty_goals", "npxg", "shots_total", "big_chances", "goals_bc",
        "touches_opp_box", "xa", "chances_created", "crosses_accurate", "dribbles_succeeded", "was_fouled",
        "touches", "pass_acc_ok", "pass_tot_ok", "aerial_duels_won", "recoveries", "tackles_won"])
    t["np_goals"] = t["goals"] - t["penalty_goals"]
    t = add_per90(t, {
        "npg_90": "np_goals", "npxg_90": "npxg", "shots_90": "shots_total", "big_chances_90": "big_chances",
        "box_touches_90": "touches_opp_box", "xa_90": "xa", "chances_created_90": "chances_created",
        "crosses_acc_90": "crosses_accurate", "dribbles_90": "dribbles_succeeded", "fouled_90": "was_fouled",
        "touches_90": "touches", "aerials_won_90": "aerial_duels_won", "recoveries_90": "recoveries",
        "tackles_won_90": "tackles_won"})
    t = add_rates(t)
    t["npxg_per_shot"] = t["npxg"] / t["shots_total"].where(t["shots_total"] > 0)
    t["finishing_adj"] = _shrunk(t["goals_bc"], t["big_chances"], [t["season"], t["role"]], k_finish,
                                empty_when_none=False)
    t = rate_attributes(t, ATT_ATTRIBUTES, ATT_GROUP)
    return add_overall(t, ATT_WEIGHTS, ATT_GROUP)


def _midfielders(d, keep_wide):
    mid = add_fixed_columns(d)
    t = season_totals(mid, [
        "minutes_played", "goals", "penalty_goals", "assists", "npxg", "xa", "chances_created",
        "touches", "passes_total", "passes_final_third", "long_balls_accurate", "ft_ok", "pa_ok",
        "duels_won", "duels_lost", "tackles_won", "interceptions", "recoveries",
        "fouls_committed", "yellow_cards"])
    t["np_goals"] = t["goals"] - t["penalty_goals"]
    t = add_per90(t, {
        "npg_90": "np_goals", "npxg_90": "npxg", "assists_90": "assists", "xa_90": "xa",
        "chances_created_90": "chances_created", "touches_90": "touches", "passes_90": "passes_total",
        "final_third_passes_90": "passes_final_third", "long_balls_acc_90": "long_balls_accurate",
        "tackles_won_90": "tackles_won", "interceptions_90": "interceptions", "recoveries_90": "recoveries",
        "fouls_90": "fouls_committed", "yellows_90": "yellow_cards"})
    t = add_rates(t)
    t = t[(t["role"] != "Wide") | keep_wide].copy()
    t = rate_attributes(t, MID_ATTRIBUTES, MID_GROUP, LOWER_IS_BETTER)
    return add_overall(t, MID_WEIGHTS, MID_GROUP)


def _defenders(d):
    dfn = add_fixed_columns(d)
    t = season_totals(dfn, [
        "minutes_played", "goals", "penalty_goals", "npxg", "xa", "chances_created", "crosses_accurate",
        "touches", "passes_total", "passes_final_third", "long_balls_accurate", "ft_ok", "pa_ok",
        "duels_won", "duels_lost", "aerial_won_ok", "aerial_tot", "ground_won_ok", "ground_tot",
        "tackles_won", "interceptions", "blocks", "clearances", "fouls_committed", "yellow_cards"])
    t["np_goals"] = t["goals"] - t["penalty_goals"]
    t = add_per90(t, {
        "npg_90": "np_goals", "npxg_90": "npxg", "xa_90": "xa", "chances_created_90": "chances_created",
        "crosses_acc_90": "crosses_accurate", "touches_90": "touches", "passes_90": "passes_total",
        "final_third_passes_90": "passes_final_third", "long_balls_acc_90": "long_balls_accurate",
        "tackles_won_90": "tackles_won", "interceptions_90": "interceptions", "blocks_90": "blocks",
        "clearances_90": "clearances", "fouls_90": "fouls_committed", "yellows_90": "yellow_cards"})
    t = add_rates(t)
    t = rate_attributes(t, DEF_ATTRIBUTES, DEF_GROUP, LOWER_IS_BETTER)
    return add_overall(t, DEF_WEIGHTS, DEF_GROUP)


def _goalkeepers(d, min_minutes):
    gk = d.copy()
    gk["gp_minutes"] = gk["minutes_played"].where(gk["goals_prevented"].notna())
    both = gk["long_balls_accurate"].notna() & gk["long_balls_total"].notna()
    gk["lba_ok"], gk["lbt_ok"] = gk["long_balls_accurate"].where(both), gk["long_balls_total"].where(both)
    t = season_totals(gk, [
        "minutes_played", "gp_minutes", "saves", "goals_conceded", "goals_prevented", "high_claims",
        "sweeper_actions", "passes_total", "touches", "long_balls_accurate", "lba_ok", "lbt_ok"])
    t = add_per90(t, {
        "long_balls_acc_90": "long_balls_accurate", "passes_90": "passes_total", "touches_90": "touches",
        "high_claims_90": "high_claims", "sweeper_90": "sweeper_actions"})
    t["goals_prevented_90"] = t["goals_prevented"] / t["gp_minutes"] * 90
    t["save_pct"]      = t["saves"] / (t["saves"] + t["goals_conceded"]) * 100
    t["long_ball_pct"] = t["lba_ok"] / t["lbt_ok"] * 100
    t = t.replace([np.inf, -np.inf], np.nan)
    t = t[t["minutes_played"] >= min_minutes].copy()
    t = rate_attributes(t, GK_ATTRIBUTES, GK_GROUP)
    return add_overall(t, GK_WEIGHTS, GK_GROUP)


def _league(d, k_finish, k_pen, att_rated, mid_rated, def_rated):
    out = add_fixed_columns(d)
    t = season_totals(out, [
        "minutes_played", "goals", "penalty_goals", "pens_taken", "npxg", "shots_total", "touches_opp_box",
        "big_chances", "goals_bc", "xa", "chances_created", "assists", "crosses_accurate",
        "dribbles_succeeded", "was_fouled", "touches", "passes_total", "pass_acc_ok", "pass_tot_ok",
        "passes_final_third", "long_balls_accurate", "ft_ok", "pa_ok", "duels_won", "duels_lost",
        "ground_won_ok", "ground_tot", "aerial_duels_won", "aerial_won_ok", "aerial_tot",
        "interceptions", "blocks", "clearances", "tackles_won", "recoveries", "fouls_committed", "yellow_cards"])
    t = t.merge(d.drop_duplicates("player_id")[["player_id", "main_position"]], on="player_id", how="left")
    t["np_goals"] = t["goals"] - t["penalty_goals"]
    t = add_per90(t, {
        "npg_90": "np_goals", "npxg_90": "npxg", "shots_90": "shots_total", "box_touches_90": "touches_opp_box",
        "xa_90": "xa", "chances_created_90": "chances_created", "assists_90": "assists",
        "crosses_acc_90": "crosses_accurate", "dribbles_90": "dribbles_succeeded", "fouled_90": "was_fouled",
        "touches_90": "touches", "passes_90": "passes_total", "final_third_passes_90": "passes_final_third",
        "long_balls_acc_90": "long_balls_accurate", "aerials_won_90": "aerial_duels_won",
        "interceptions_90": "interceptions", "blocks_90": "blocks", "clearances_90": "clearances",
        "tackles_won_90": "tackles_won", "recoveries_90": "recoveries",
        "fouls_90": "fouls_committed", "yellows_90": "yellow_cards"})
    t = add_rates(t)
    t["finishing_adj"] = _shrunk(t["goals_bc"], t["big_chances"], t["season"], k_finish)
    t["penalty_adj"] = _shrunk(t["penalty_goals"], t["pens_taken"], t["season"], k_pen)
    t = rate_attributes(t, ALL_ATTRIBUTES, ALL_GROUP, LOWER_IS_BETTER)
    t = t.rename(columns={a: f"{a} (all)" for a in ALL_ATTRIBUTES})
    all_scores = [f"{a} (all)" for a in ALL_ATTRIBUTES]

    pos = pd.concat([
        att_rated[["season", "player_id", "Overall"] + list(ATT_ATTRIBUTES)],
        mid_rated[["season", "player_id", "Overall"] + list(MID_ATTRIBUTES)],
        def_rated[["season", "player_id", "Overall"] + list(DEF_ATTRIBUTES)],
    ], ignore_index=True)
    pos = pos.rename(columns={c: f"{c} (position)" for c in pos.columns if c not in ("season", "player_id")})
    cols = ["season", "player_id", "player", "team", "main_position", "role", "minutes_played"] + all_scores
    return t[cols].merge(pos, on=["season", "player_id"], how="left")


# ------------------------------------------------------------------ the window functions
def build_ratings(df, roles, season, md_from, md_to, min_share=MIN_SHARE, gk_min_share=GK_MIN_SHARE,
                  k_finish=K_FINISH, k_pen=K_PEN, keep_wide=KEEP_WIDE):
    """Ratings from matchdays md_from..md_to (both included) of one season.
    df and roles come from prepare(). Returns (position_ratings, league_ratings)."""
    w = df[(df["season"] == season) & df["matchday"].between(md_from, md_to)]
    if w.empty:
        raise ValueError(f"No matches for {season} matchdays {md_from}-{md_to}.")
    window_minutes = w["matchday"].nunique() * 90
    mins = w.groupby("player_id")["minutes_played"].sum()
    pool = w[w["player_id"].map(mins) >= window_minutes * min_share].copy()
    pool["role"] = pool["player_id"].map(roles)
    pool = pool.dropna(subset=["main_position", "role"])
    outfield = pool.drop(columns=GK_COLS)

    att_rated = _attackers(outfield[outfield["main_position"] == "FW"], k_finish)
    mid_rated = _midfielders(outfield[outfield["main_position"] == "MF"], keep_wide)
    def_rated = _defenders(outfield[outfield["main_position"] == "DF"])
    gk_rated  = _goalkeepers(pool[pool["main_position"] == "GK"], window_minutes * gk_min_share)

    front = ["season", "player_id", "player", "team", "position", "role", "minutes_played", "Overall"]
    position = pd.concat([
        att_rated[front[:4] + front[5:] + list(ATT_ATTRIBUTES)].assign(position="FW"),
        mid_rated[front[:4] + front[5:] + list(MID_ATTRIBUTES)].assign(position="MF"),
        def_rated[front[:4] + front[5:] + list(DEF_ATTRIBUTES)].assign(position="DF"),
        gk_rated[front[:4] + front[5:] + list(GK_ATTRIBUTES)].assign(position="GK"),
    ], ignore_index=True)
    position = position[front + [c for c in position.columns if c not in front]]

    league = _league(outfield[outfield["main_position"].isin(["FW", "MF", "DF"])],
                     k_finish, k_pen, att_rated, mid_rated, def_rated)

    for t in (position, league):
        t.insert(1, "md_from", md_from)
        t.insert(2, "md_to", md_to)
    return position, league


def ratings_before(df, roles, season, matchday, last_n=5, **kwargs):
    """Ratings from the last_n matchdays BEFORE `matchday` (never includes it), e.g. as pre-match features."""
    if matchday <= 1:
        raise ValueError("Matchday 1 has no earlier matchdays in the same season.")
    return build_ratings(df, roles, season, max(1, matchday - last_n), matchday - 1, **kwargs)
