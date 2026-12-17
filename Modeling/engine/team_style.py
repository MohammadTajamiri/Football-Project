"""Team style before kickoff: how a team usually plays, from earlier matches only.

Walks through the calendar day by day, like a live season:
  1. before a matchday's games, take a snapshot of every team's blended style (form + identity),
  2. z-score each trait against the other teams of the league at that moment,
  3. after the games, add their numbers to each team's history.
The same walk gives the features for training rows AND for unplayed fixtures (the app).
Each league is walked on its own: z-scores, last-season priors and promoted-team priors stay inside the league.
"""
import warnings

import numpy as np
import pandas as pd

from . import config as cfg


def trait_values(team_matches):
    """One row per team-match: the raw value of every style trait in that match."""
    tm = team_matches
    vals = pd.DataFrame({name: tm.eval(expr) for name, expr in cfg.STYLE_TRAITS.items()})
    vals = vals.replace([np.inf, -np.inf], np.nan)
    keys = tm[["match_id", "season", "kickoff_utc", "team"]].assign(gf=tm["goals"], ga=tm["opp_goals"])
    return pd.concat([keys.reset_index(drop=True), vals.reset_index(drop=True)], axis=1)


def _wavg(a, wa, b, wb):
    """Weighted average of two vectors that may contain NaN (a NaN side is ignored)."""
    a_ok, b_ok = ~np.isnan(a), ~np.isnan(b)
    num = np.where(a_ok, a * wa, 0) + np.where(b_ok, b * wb, 0)
    den = np.where(a_ok, wa, 0) + np.where(b_ok, wb, 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, num / den, np.nan)


def _blend(hist, prev, n_traits):
    """form (last FORM_N) + identity (season so far, shrunk toward last season)."""
    prev = np.full(n_traits, np.nan) if prev is None else prev
    n = len(hist)
    if n == 0:
        return prev.copy()
    h = np.vstack(hist)
    with np.errstate(invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        season_avg = np.nanmean(h, axis=0)
        form = np.nanmean(h[-cfg.FORM_N:], axis=0)
    identity = _wavg(season_avg, n, prev, cfg.K_PREV)
    nf = min(n, cfg.FORM_N)
    form = _wavg(form, nf, identity, cfg.K_FORM)
    return _wavg(form, cfg.W_FORM, identity, 1 - cfg.W_FORM)


def _season_tables(tv):
    """Per season: each team's average of every trait, and its points (for the relegation prior)."""
    traits = list(cfg.STYLE_TRAITS)
    means = tv.groupby(["season", "team"])[traits].mean()
    pts = np.select([tv["gf"] > tv["ga"], tv["gf"] == tv["ga"]], [3, 1], 0)
    points = tv.assign(pts=pts).groupby(["season", "team"])["pts"].sum()
    return means, points


def style_features(team_matches, matches):
    """Pre-match style for every (match_id, team) in `matches` (played or not), league by league.

    Returns one row per team per match with:
      style_<trait>  z-score against the league's teams at that moment
      level_<trait>  the blended raw value (e.g. level_shots = shots per match it 'usually' takes)
      games_before   matches already played this season
    """
    if "league" not in matches:
        return _style_one_league(team_matches, matches)
    parts = [_style_one_league(team_matches[team_matches["league"] == lg], matches[matches["league"] == lg])
             for lg in matches["league"].unique()]
    return pd.concat(parts, ignore_index=True)


def _style_one_league(team_matches, matches):
    traits = list(cfg.STYLE_TRAITS)
    k = len(traits)
    tv = trait_values(team_matches)
    vec = dict(zip(zip(tv["match_id"], tv["team"]), tv[traits].to_numpy(dtype=float)))
    means, points = _season_tables(tv)
    seasons = sorted(matches["season"].unique())

    out = []
    for i, season in enumerate(seasons):
        sm = matches[matches["season"] == season].sort_values("kickoff_utc")
        teams = sorted(set(sm["home_team"]) | set(sm["away_team"]))
        prev_season = seasons[i - 1] if i > 0 else None
        prev = {}
        if prev_season is not None and prev_season in means.index.get_level_values(0):
            pm = means.loc[prev_season]
            relegated = points.loc[prev_season].nsmallest(3).index
            promoted_prior = pm.loc[relegated].mean().to_numpy()
            for t in teams:
                prev[t] = pm.loc[t].to_numpy() if t in pm.index else promoted_prior
        hist = {t: [] for t in teams}

        for _, day in sm.groupby(sm["kickoff_utc"].dt.normalize(), sort=True):
            snap = np.vstack([_blend(hist[t], prev.get(t), k) for t in teams])
            with np.errstate(invalid="ignore"), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                mu, sd = np.nanmean(snap, axis=0), np.nanstd(snap, axis=0, ddof=1)
            z = (snap - mu) / np.where(sd > 0, sd, np.nan)
            idx = {t: j for j, t in enumerate(teams)}
            for r in day.itertuples(index=False):
                for team in (r.home_team, r.away_team):
                    j = idx[team]
                    row = {"match_id": r.match_id, "team": team, "games_before": len(hist[team])}
                    row.update({f"style_{t}": z[j, c] for c, t in enumerate(traits)})
                    row.update({f"level_{t}": snap[j, c] for c, t in enumerate(traits)})
                    out.append(row)
            for r in day.itertuples(index=False):              # learn from the played games of the day
                for team in (r.home_team, r.away_team):
                    v = vec.get((r.match_id, team))
                    if v is not None:
                        hist[team].append(v)
    return pd.DataFrame(out)


def style_labels(style_row):
    """Plain-language description of one team's style row (for the app), from its z-scores."""
    words = {
        "passes": ("high possession", "low possession"), "long_ball_pct": ("direct", "short build-up"),
        "cross_pct": ("crossing-heavy", "rarely crosses"), "shots": ("high shot volume", "low shot volume"),
        "box_shot_pct": ("box-focused", "shoots from range"), "def_actions": ("busy defence", "few defensive actions"),
        "passes_allowed": ("lets opponents play", "presses / denies passes"),
        "fouls": ("foul-heavy", "rarely fouls"), "cards": ("card-prone", "few cards"),
    }
    out = []
    for trait, (hi, lo) in words.items():
        z = style_row.get(f"style_{trait}")
        if z is not None and pd.notna(z) and abs(z) >= 1:
            out.append(f"{hi if z > 0 else lo} ({z:+.1f} std)")
    return ", ".join(out) if out else "balanced"
