"""Player ratings before kickoff: 'last 5 appearances, shrunk toward the last 20'.

For every appearance of every player we look only at his EARLIER appearances (any season):
  effective totals = totals of the last SHORT_N apps + (K_MINUTES / minutes of last LONG_N apps) * totals of the last LONG_N apps
so the long window always adds about K_MINUTES of 'typical' minutes. A player with 3 recent good games moves,
but not as much as a player with 5 full ones.
Then per-90 numbers -> percentile 1-99 within (league, season, main position) -> your attribute formula
(average of the stat ratings, rated again).
The windows follow the PLAYER across leagues (a transfer keeps his history); the percentile compares him with
the players of the league the match is in.
"""
import sys

import numpy as np
import pandas as pd

from . import config as cfg

if str(cfg.PLAYER_RATINGS_DIR) not in sys.path:
    sys.path.append(str(cfg.PLAYER_RATINGS_DIR))
import player_ratings as pr        # noqa: E402  your module: prepare() (roles) and add_fixed_columns()

COUNT_COLS = ["goals", "penalty_goals", "npxg", "shots_total", "touches_opp_box", "big_chances", "goals_bc",
              "xa", "chances_created", "assists", "crosses_accurate", "dribbles_succeeded", "was_fouled",
              "touches", "passes_total", "pass_acc_ok", "pass_tot_ok", "passes_final_third",
              "long_balls_accurate", "ft_ok", "pa_ok", "duels_won", "duels_lost", "ground_won_ok", "ground_tot",
              "aerial_duels_won", "aerial_won_ok", "aerial_tot", "interceptions", "blocks", "clearances",
              "tackles_won", "recoveries", "fouls_committed", "yellow_cards",
              # keepers
              "goals_prevented", "gp_minutes", "saves", "goals_conceded", "lba_ok", "lbt_ok"]


def prepare_players(player_matches, verbose=True):
    """Main position (GK/DF/MF/FW) and role for every player, using your player_ratings.prepare()."""
    df, roles = pr.prepare(player_matches, verbose=verbose)
    df["role"] = df["player_id"].map(roles)
    return df, roles


def _window_sums(d, cols, include_current):
    """Sums over each player's last SHORT_N and LONG_N appearances (excluding the current one unless asked)."""
    g = d.groupby("player_id", sort=False)
    cs = g[cols].cumsum()
    cs_g = cs.groupby(d["player_id"], sort=False)
    end = cs if include_current else cs_g.shift(1).fillna(0)
    lag = 0 if include_current else 1
    out = {}
    for name, n in [("s", cfg.SHORT_N), ("l", cfg.LONG_N)]:
        start = cs_g.shift(n + lag).fillna(0)
        out[name] = end - start
    return out["s"], out["l"]


def _base(d):
    """Count columns + the minutes in which each stat was recorded (some stats are missing in some seasons)."""
    d = pr.add_fixed_columns(d)
    d["gp_minutes"] = d["minutes_played"].where(d["goals_prevented"].notna())
    both = d["long_balls_accurate"].notna() & d["long_balls_total"].notna()
    d["lba_ok"], d["lbt_ok"] = d["long_balls_accurate"].where(both), d["long_balls_total"].where(both)
    vals = pd.DataFrame({c: d[c].fillna(0) for c in COUNT_COLS})
    mins = pd.DataFrame({f"min_{c}": d["minutes_played"].where(d[c].notna(), 0) for c in COUNT_COLS})
    base = pd.concat([d[["player_id"]], d[["minutes_played"]], vals, mins], axis=1)
    cols = ["minutes_played"] + COUNT_COLS + list(mins.columns)
    return d, base, cols


# per-90 stat name : count column (the rest are rates, built in _stats)
PER90 = {"npxg_90": "npxg", "shots_90": "shots_total", "box_touches_90": "touches_opp_box",
         "xa_90": "xa", "chances_created_90": "chances_created", "assists_90": "assists",
         "crosses_acc_90": "crosses_accurate", "dribbles_90": "dribbles_succeeded",
         "fouled_90": "was_fouled", "touches_90": "touches", "passes_90": "passes_total",
         "final_third_passes_90": "passes_final_third", "long_balls_acc_90": "long_balls_accurate",
         "aerials_won_90": "aerial_duels_won", "interceptions_90": "interceptions",
         "blocks_90": "blocks", "clearances_90": "clearances", "tackles_won_90": "tackles_won",
         "recoveries_90": "recoveries", "fouls_90": "fouls_committed", "yellows_90": "yellow_cards"}


def _stats(eff, d, k_finish):
    """Per-90 numbers and rates from summed counts `eff` (a window of matches, or one match)."""
    def p90(c):
        m = eff[f"min_{c}"]
        return (eff[c] / m * 90).where(m > 0)

    def ratio(a, b):
        return (eff[a] / eff[b] * 100).where((eff[b] > 0) & (eff[f"min_{b}"] > 0))

    t = pd.DataFrame(index=eff.index)
    t["npg_90"] = p90("goals") - p90("penalty_goals")
    for new, c in PER90.items():
        t[new] = p90(c)
    t["pass_pct"] = ratio("pass_acc_ok", "pass_tot_ok")
    t["final_third_share"] = ratio("ft_ok", "pa_ok")
    duels = eff["duels_won"] + eff["duels_lost"]
    t["duel_win_pct"] = (eff["duels_won"] / duels * 100).where((duels > 0) & (eff["min_duels_won"] > 0))
    t["ground_win_pct"] = ratio("ground_won_ok", "ground_tot")
    t["aerial_win_pct"] = ratio("aerial_won_ok", "aerial_tot")
    bc_avg = d["goals_bc"].sum() / d["big_chances"].sum()
    t["finishing_adj"] = ((eff["goals_bc"] + k_finish * bc_avg) / (eff["big_chances"] + k_finish) * 100
                          ).where(eff["min_big_chances"] > 0)
    # keepers
    t["goals_prevented_90"] = (eff["goals_prevented"] / eff["gp_minutes"] * 90).where(eff["gp_minutes"] > 0)
    faced = eff["saves"] + eff["goals_conceded"]
    t["save_pct"] = (eff["saves"] / faced * 100).where(faced > 0)
    t["long_ball_pct"] = ratio("lba_ok", "lbt_ok")
    return t.replace([np.inf, -np.inf], np.nan)


def _per90_table(d, include_current=False):
    """Effective (blended last 5 + last 20) per-90 numbers and rates for each appearance."""
    d, base, cols = _base(d)
    s, l = _window_sums(base, cols, include_current)
    w = (cfg.K_MINUTES / l["minutes_played"]).where(l["minutes_played"] > 0, 0)
    eff = s + l.mul(w, axis=0)
    ok = l["minutes_played"] >= cfg.MIN_HISTORY_MINUTES
    t = _stats(eff, d, cfg.K_FINISH).where(ok)
    t["history_minutes"] = l["minutes_played"]
    return t


def _rate(t, group_keys, attributes):
    """Your method: percentile of each stat (1-99) inside the group, mean per attribute, rated again."""
    out = pd.DataFrame(index=t.index)
    g = t.groupby(group_keys)
    stat_r = {}
    for stats in attributes.values():
        for s in stats:
            if s not in stat_r:
                stat_r[s] = g[s].rank(pct=True, ascending=s not in cfg.LOWER_IS_BETTER) * 100
    for attr, stats in attributes.items():
        score = pd.concat([stat_r[s] for s in stats], axis=1).mean(axis=1)
        out[attr] = (score.groupby([t[k] for k in group_keys]).rank(pct=True) * 100).round().clip(1, 99)
    return out


def player_form(df, include_current=False, scope="league", return_stats=False):
    """Pre-match attribute ratings for every appearance in df (from prepare_players).

    include_current=False: ratings BEFORE each match (training rows).
    include_current=True : ratings AFTER each match (the latest row per player = his current form, for the app).
    scope="league": percentiles within (league, season, position)  -> what the model uses
    scope="all"   : percentiles within (season, position) across all leagues together  -> 'good in general'
    return_stats  : also return the per-90 numbers the ratings are built from (prefixed stat_)
    """
    d = df.sort_values(["kickoff_utc", "match_id"]).reset_index(drop=True)
    t = _per90_table(d, include_current)
    if "league" not in d:
        d["league"] = cfg.REFERENCE_LEAGUE
    t[["league", "season", "main_position"]] = d[["league", "season", "main_position"]]
    lg = ["league"] if scope == "league" else []

    rated = []
    outfield = t["main_position"].isin(["DF", "MF", "FW"])
    rated.append(_rate(t[outfield], lg + ["season", "main_position"], cfg.OUTFIELD_ATTRIBUTES))
    rated.append(_rate(t[t["main_position"] == "GK"], lg + ["season"], cfg.GK_ATTRIBUTES))
    r = pd.concat(rated).reindex(d.index)

    keys = d[["match_id", "kickoff_utc", "league", "season", "player_id", "player", "team_id", "team", "is_starter",
              "minutes_played", "main_position", "role"] + [c for c in ["matchday"] if c in d]]
    parts = [keys, r]
    if return_stats:
        parts.append(t.drop(columns=["league", "season", "main_position", "history_minutes"]).add_prefix("stat_"))
    out = pd.concat(parts, axis=1)
    out["has_history"] = t["history_minutes"] >= cfg.MIN_HISTORY_MINUTES
    return out


# raw counts kept for the match report (what he actually did)
MATCH_COUNTS = ["goals", "npxg", "shots_total", "big_chances", "goals_bc", "assists", "chances_created",
                "touches_opp_box", "dribbles_succeeded", "passes_total", "tackles_won", "interceptions",
                "clearances", "aerial_duels_won", "fouls_committed", "yellow_cards", "saves", "goals_conceded"]


def match_performance(df):
    """Every appearance rated on THAT match alone.

    Per-90 numbers of the single match -> percentile 1-99 against every performance of the same position in the
    same season across ALL leagues (only appearances with MIN_MATCH_MINUTES+) -> your attribute formula.
    Finishing uses a light shrink (K_FINISH_MATCH) so 0 from 6 big chances scores lower than 0 from 1.
    Returns keys, raw counts (raw_*), per-90 numbers (stat_*) and the attribute scores."""
    d = df.sort_values(["kickoff_utc", "match_id"]).reset_index(drop=True)
    d, base, cols = _base(d)
    t = _stats(base[cols], d, cfg.K_FINISH_MATCH)
    t["finishing_adj"] = t["finishing_adj"].where(d["big_chances"].fillna(0) > 0)   # no big chance: nothing to judge
    ok = d["minutes_played"] >= cfg.MIN_MATCH_MINUTES
    t = t.where(ok)
    t[["season", "main_position"]] = d[["season", "main_position"]]
    rated = []
    outfield = t["main_position"].isin(["DF", "MF", "FW"]) & ok
    rated.append(_rate(t[outfield], ["season", "main_position"], cfg.OUTFIELD_ATTRIBUTES))
    rated.append(_rate(t[(t["main_position"] == "GK") & ok], ["season"], cfg.GK_ATTRIBUTES))
    r = pd.concat(rated).reindex(d.index)
    keys = d[["match_id", "kickoff_utc", "league", "season", "matchday", "player_id", "player", "team",
              "main_position", "role", "is_starter", "minutes_played"]]
    raw = d[[c for c in MATCH_COUNTS if c in d]].add_prefix("raw_")
    stats = t.drop(columns=["season", "main_position"]).add_prefix("stat_")
    return pd.concat([keys, raw, stats, r], axis=1)


def latest_form(df):
    """Each player's current ratings (after his last appearance): what the app uses for an upcoming match."""
    f = player_form(df, include_current=True)
    return f.sort_values("kickoff_utc").groupby("player_id").tail(1).set_index("player_id")
