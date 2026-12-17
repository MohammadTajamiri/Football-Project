"""Referees and each referee's pre-match card and foul averages, per league.

Names: Premier League from football-data.co.uk (E0_<season>.csv, every season); La Liga and Serie A from
football.db (only the current season has names). A match without a name gets its league's average."""
import numpy as np
import pandas as pd

from . import config as cfg

# football-data.co.uk name -> football.db name
TEAM_NAMES = {
    "Brighton": "Brighton & Hove Albion", "Coventry": "Coventry City", "Hull": "Hull City",
    "Ipswich": "Ipswich Town", "Leeds": "Leeds United", "Leicester": "Leicester City", "Luton": "Luton Town",
    "Man City": "Manchester City", "Man United": "Manchester United", "Newcastle": "Newcastle United",
    "Nott'm Forest": "Nottingham Forest", "Tottenham": "Tottenham Hotspur", "West Ham": "West Ham United",
    "Wolves": "Wolverhampton Wanderers",
}


def load_referees():
    """One row per match in the football-data files: season, home_team, away_team, referee."""
    out = []
    for f in sorted(cfg.FOOTBALL_DATA_DIR.glob("E0_*.csv")):
        code = f.stem.split("_")[1]                                  # "2627"
        season = f"20{code[:2]}/{code[2:]}"
        d = pd.read_csv(f, encoding="utf-8-sig", usecols=["Date", "HomeTeam", "AwayTeam", "Referee"])
        d = d.dropna(subset=["HomeTeam"])
        out.append(pd.DataFrame({
            "season": season,
            "home_team": d["HomeTeam"].replace(TEAM_NAMES),
            "away_team": d["AwayTeam"].replace(TEAM_NAMES),
            "referee": d["Referee"].str.strip(),
        }))
    return pd.concat(out, ignore_index=True)


def attach_referees(matches):
    """Add a `referee` column to a match table: football-data.co.uk for the Premier League
    (season + home + away is unique in a league season), football.db's name otherwise."""
    ref = load_referees().assign(league="Premier League")
    out = matches.merge(ref, on=["league", "season", "home_team", "away_team"], how="left")
    if "db_referee" in out:
        out["referee"] = out["referee"].fillna(out["db_referee"])
    return out


def referee_features(team_matches, matches):
    """Per match: the referee's cards and fouls per match (both teams together) from his EARLIER matches,
    shrunk toward HIS LEAGUE's average of all earlier matches with K_REFEREE matches of weight.
    No referee name -> the league average.

    Returns one row per match_id: referee, ref_matches, ref_cards_pg, ref_fouls_pg."""
    played = (team_matches.groupby("match_id")
                          .agg(cards=("cards", "sum"), fouls=("fouls", "sum")).reset_index())
    cols = ["match_id", "league", "season", "home_team", "away_team", "kickoff_utc"]
    m = attach_referees(matches[cols + [c for c in ["db_referee"] if c in matches]])
    m = m.merge(played, on="match_id", how="left").sort_values(["kickoff_utc", "match_id"]).reset_index(drop=True)

    k = cfg.K_REFEREE
    rows = []
    for league, lm in m.groupby("league", sort=False):
        league_n, league_cards, league_fouls = 0, 0.0, 0.0
        ref_state = {}                                       # referee -> [n, cards, fouls]
        for _, day in lm.groupby(lm["kickoff_utc"].dt.normalize(), sort=True):
            lc = league_cards / league_n if league_n else np.nan
            lf = league_fouls / league_n if league_n else np.nan
            for _, r in day.iterrows():                      # features use only earlier days
                n, c, f = ref_state.get(r["referee"], [0, 0.0, 0.0]) if pd.notna(r["referee"]) else [0, 0.0, 0.0]
                rows.append({"match_id": r["match_id"], "referee": r["referee"], "ref_matches": n,
                             "ref_cards_pg": (c + k * lc) / (n + k) if league_n else np.nan,
                             "ref_fouls_pg": (f + k * lf) / (n + k) if league_n else np.nan})
            for _, r in day.iterrows():                      # then learn from this day's results
                if pd.isna(r["cards"]):
                    continue
                league_n += 1; league_cards += r["cards"]; league_fouls += r["fouls"]
                if pd.notna(r["referee"]):
                    s = ref_state.setdefault(r["referee"], [0, 0.0, 0.0])
                    s[0] += 1; s[1] += r["cards"]; s[2] += r["fouls"]
    return pd.DataFrame(rows)


def referee_table(team_matches, matches):
    """Every referee's CURRENT averages (all played matches), shrunk toward his league's average like
    referee_features. Index = referee; one 'League average' row per league is named '<league> average'.
    Columns: league, matches, ref_cards_pg, ref_fouls_pg. For the app's referee dropdown."""
    played = (team_matches.groupby("match_id")
                          .agg(cards=("cards", "sum"), fouls=("fouls", "sum")).reset_index())
    cols = ["match_id", "league", "season", "home_team", "away_team"]
    m = attach_referees(matches[cols + [c for c in ["db_referee"] if c in matches]]).merge(played, on="match_id")
    k = cfg.K_REFEREE
    out = []
    for league, g in m.groupby("league"):
        lc, lf = g["cards"].mean(), g["fouls"].mean()
        g = g.dropna(subset=["referee"])
        t = g.groupby("referee").agg(matches=("match_id", "size"), cards=("cards", "sum"), fouls=("fouls", "sum"))
        t["ref_cards_pg"] = (t["cards"] + k * lc) / (t["matches"] + k)
        t["ref_fouls_pg"] = (t["fouls"] + k * lf) / (t["matches"] + k)
        t = t[["matches", "ref_cards_pg", "ref_fouls_pg"]].sort_values("matches", ascending=False)
        t.loc[f"{league} average"] = [np.nan, lc, lf]
        out.append(t.assign(league=league))
    return pd.concat(out)[["league", "matches", "ref_cards_pg", "ref_fouls_pg"]]
