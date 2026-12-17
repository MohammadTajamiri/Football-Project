"""Load the domestic-league matches (cfg.LEAGUES) and players from football.db, one row per team per match."""
import sqlite3
from contextlib import contextmanager

import pandas as pd

from . import config as cfg

_TEAM_STATS = ["possession_pct", "xg", "npxg", "xgot", "total_shots", "shots_on_target", "shots_inside_box",
               "big_chances", "big_chances_missed", "passes_total", "passes_own_half", "passes_opp_half",
               "long_balls_total", "long_balls_accurate", "crosses_total", "crosses_accurate",
               "touches_opp_box", "corners", "offsides", "fouls", "yellow_cards", "red_cards",
               "tackles_won", "interceptions", "blocks", "clearances", "keeper_saves", "duels_won",
               "ground_duels_total", "ground_duels_won", "aerial_duels_total", "aerial_duels_won",
               "dribbles_attempted", "dribbles_succeeded"]


def _ids():
    return ", ".join(str(i) for i in cfg.COMPETITION_IDS)


@contextmanager
def connect():
    """Read-only connection that is CLOSED afterwards (the updater must be able to replace football.db)."""
    con = sqlite3.connect(cfg.DB_PATH.as_uri() + "?mode=ro", uri=True)
    try:
        yield con
    finally:
        con.close()


def load_matches():
    """Every league match, played or not (fixtures have empty scores), with a `league` column."""
    sql = f"""
    SELECT m.match_id, s.competition_id, s.name AS season, m.round_no AS matchday, m.kickoff_utc,
           m.home_team_id, h.name AS home_team, m.away_team_id, a.name AS away_team,
           m.home_score, m.away_score, r.name AS db_referee
    FROM matches m
    LEFT JOIN referees r ON r.referee_id = m.referee_id
    JOIN seasons s ON s.season_id = m.season_id
    JOIN teams h ON h.team_id = m.home_team_id
    JOIN teams a ON a.team_id = m.away_team_id
    WHERE s.competition_id IN ({_ids()})
    ORDER BY m.kickoff_utc, m.match_id"""
    with connect() as con:
        m = pd.read_sql_query(sql, con)
    m["kickoff_utc"] = pd.to_datetime(m["kickoff_utc"])
    m["league"] = m.pop("competition_id").map(cfg.LEAGUES)
    m["date"] = m["kickoff_utc"].dt.normalize()
    m["played"] = m["home_score"].notna()
    return m


def load_team_matches():
    """One row per team per PLAYED match: the team's stats, and the opponent's stats prefixed opp_.

    Short names used everywhere in the engine:
      shots = total_shots, goals = goals scored, passes = accurate passes (own + opp half),
      cards = yellow + red.
    """
    stats = ", ".join(f"t.{c}" for c in _TEAM_STATS)
    sql = f"""
    SELECT t.match_id, t.team_id, {stats}
    FROM team_match_stats t
    JOIN matches m ON m.match_id = t.match_id
    JOIN seasons s ON s.season_id = m.season_id
    WHERE s.competition_id IN ({_ids()}) AND t.period = 'ALL'"""
    with connect() as con:
        ts = pd.read_sql_query(sql, con)
    m = load_matches()
    m = m[m["played"]]

    rows = []
    for side, other in [("home", "away"), ("away", "home")]:
        r = m[["match_id", "league", "season", "matchday", "kickoff_utc", "date"]].copy()
        r["team_id"], r["team"] = m[f"{side}_team_id"], m[f"{side}_team"]
        r["opp_id"], r["opponent"] = m[f"{other}_team_id"], m[f"{other}_team"]
        r["is_home"] = int(side == "home")
        r["goals"], r["opp_goals_score"] = m[f"{side}_score"], m[f"{other}_score"]
        rows.append(r)
    tm = pd.concat(rows, ignore_index=True)

    tm = tm.merge(ts, on=["match_id", "team_id"], how="inner")
    tm = tm.rename(columns={"total_shots": "shots"})
    tm["passes"] = tm["passes_own_half"] + tm["passes_opp_half"]
    tm["cards"] = tm["yellow_cards"] + tm["red_cards"]

    own = ["shots", "shots_on_target", "xg", "passes", "fouls", "cards", "goals"]
    opp = tm[["match_id", "team_id"] + own].rename(columns={"team_id": "opp_id", **{c: f"opp_{c}" for c in own}})
    tm = tm.merge(opp, on=["match_id", "opp_id"], how="left").drop(columns="opp_goals_score")
    return tm.sort_values(["kickoff_utc", "match_id", "is_home"], ascending=[True, True, False]).reset_index(drop=True)


def load_player_matches():
    """One row per player per PLAYED match with minutes > 0, in the format of player_stats_per_match.csv
    (so your player_ratings.prepare() works on it)."""
    sql = f"""
    SELECT p.*, pl.name AS player, s.competition_id, s.name AS season, m.round_no AS matchday, m.kickoff_utc,
           tm.name AS team
    FROM player_match_stats p
    JOIN players pl ON pl.player_id = p.player_id
    JOIN matches m  ON m.match_id = p.match_id
    JOIN seasons s  ON s.season_id = m.season_id
    JOIN teams tm   ON tm.team_id = p.team_id
    WHERE s.competition_id IN ({_ids()}) AND p.minutes_played > 0"""
    with connect() as con:
        pm = pd.read_sql_query(sql, con)
    pm["kickoff_utc"] = pd.to_datetime(pm["kickoff_utc"])
    pm["league"] = pm.pop("competition_id").map(cfg.LEAGUES)
    pm["match_date"] = pm["kickoff_utc"].dt.strftime("%Y-%m-%d")
    return pm.sort_values(["kickoff_utc", "match_id", "team_id"]).reset_index(drop=True)
