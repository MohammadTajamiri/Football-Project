"""League-table context before kickoff: where a team stands, what is at stake, and its recent results.

Walks each league season day by day, like team_style. Before a day's games:
  1. the table from earlier results only (points, goal difference, goals; point deductions applied from their date),
  2. each team's current strength: attack = blend of its xG and goals per match, defence = the same conceded
     (the pre-match 'level' values of team_style, so last 5 + season + last season),
  3. the rest of the season simulated N_SIMS times (Poisson scorelines from the strengths, home advantage),
  4. per team: the chance of each spot (title, top 4, top 6, bottom 3), and for each match played that day the
     SWING: chance of the spot if the team wins this match minus the chance if it loses
     (read from the simulations where this match ended in a win / a loss),
  5. form: wins, draws, losses and points per game in the team's last FORM10_N matches of THIS season.
Then the day's results are added to the table.

Output: one row per (match_id, team), for played matches AND fixtures.
"""
import numpy as np
import pandas as pd
from scipy.stats import rankdata

from . import config as cfg

SPOTS = {"title": ("top", 1), "top4": ("top", 4), "top6": ("top", 6), "bottom3": ("bottom", 3)}


def _deductions(league, season):
    """[(date, team, points)] for this league season."""
    return [(pd.Timestamp(d), t, p) for lg, s, t, d, p in cfg.POINT_DEDUCTIONS if lg == league and s == season]


def _strengths(style, teams, day):
    """Attack and defence per team as known on `day`: the level row of each team's first match on/after `day`
    (style rows only use earlier matches, and a team's levels only change when it plays)."""
    att, dfn = np.full(len(teams), np.nan), np.full(len(teams), np.nan)
    for i, t in enumerate(teams):
        s = style.get(t)
        if s is None:
            continue
        j = np.searchsorted(s["day"].to_numpy(), np.datetime64(day))
        if j >= len(s):
            j = len(s) - 1
        r = s.iloc[j]
        a, d = [r["level_xg"], r["level_goals"]], [r["level_xg_against"], r["level_goals_against"]]
        att[i] = np.nanmean(a) if np.isfinite(a).any() else np.nan
        dfn[i] = np.nanmean(d) if np.isfinite(d).any() else np.nan
    known = np.r_[att, dfn]
    known = known[np.isfinite(known)]
    mu = known.mean() if len(known) else cfg.DEFAULT_GOALS        # very first day of the data: all teams equal
    att = np.where(np.isnan(att), mu, att)
    dfn = np.where(np.isnan(dfn), mu, dfn)
    return att, dfn, mu


def _simulate(rem_h, rem_a, att, dfn, mu, pts, gd, gf, rng):
    """Simulate the remaining fixtures N_SIMS times. Returns (final positions N x T, home goals, away goals)."""
    n, T = cfg.N_SIMS, len(pts)
    lam_h = att[rem_h] * dfn[rem_a] / mu * cfg.HOME_ADV
    lam_a = att[rem_a] * dfn[rem_h] / mu / cfg.HOME_ADV
    gh = rng.poisson(lam_h, (n, len(rem_h)))
    ga = rng.poisson(lam_a, (n, len(rem_h)))
    ph = np.where(gh > ga, 3, np.where(gh == ga, 1, 0))
    pa = np.where(ga > gh, 3, np.where(gh == ga, 1, 0))
    H = np.zeros((len(rem_h), T)); H[np.arange(len(rem_h)), rem_h] = 1
    A = np.zeros((len(rem_h), T)); A[np.arange(len(rem_h)), rem_a] = 1
    P = pts + ph @ H + pa @ A
    D = gd + (gh - ga) @ H + (ga - gh) @ A
    F = gf + gh @ H + ga @ A
    score = P * 1e6 + D * 1e3 + F + rng.random((n, T)) * 0.5       # points, goal difference, goals, then a coin
    order = np.argsort(-score, axis=1)
    pos = np.empty_like(order)
    pos[np.arange(n)[:, None], order] = np.arange(1, T + 1)
    return pos, gh, ga


def _in_spot(pos, T, spot):
    side, k = SPOTS[spot]
    return pos <= k if side == "top" else pos > T - k


def _one_season(sm, style, league, season, rng):
    teams = sorted(set(sm["home_team"]) | set(sm["away_team"]))
    T = len(teams)
    idx = {t: i for i, t in enumerate(teams)}
    pts, gd, gf, gp = (np.zeros(T) for _ in range(4))
    results = {t: [] for t in teams}                        # this season's results: 'W', 'D', 'L'
    deductions = _deductions(league, season)
    applied = set()
    st = {t: style[t] for t in teams if t in style}
    sm = sm.assign(day=sm["kickoff_utc"].dt.normalize()).sort_values(["kickoff_utc", "match_id"])
    played_before = np.zeros(len(sm), dtype=bool)
    out = []

    for day, today in sm.groupby("day", sort=True):
        for d, t, p in deductions:                          # deductions from the day they were applied
            if d <= day and (d, t) not in applied:
                pts[idx[t]] -= p
                applied.add((d, t))
        rem = sm[~played_before]
        rem_h = rem["home_team"].map(idx).to_numpy()
        rem_a = rem["away_team"].map(idx).to_numpy()
        att, dfn, mu = _strengths(st, teams, day)
        pos, gh, ga = _simulate(rem_h, rem_a, att, dfn, mu, pts, gd, gf, rng)
        chance = {s: _in_spot(pos, T, s).mean(axis=0) for s in SPOTS}
        position = rankdata(-(pts * 1e6 + gd * 1e3 + gf), method="average")
        col = {mid: j for j, mid in enumerate(rem["match_id"])}

        for r in today.itertuples(index=False):
            j = col[r.match_id]
            hw, aw = gh[:, j] > ga[:, j], ga[:, j] > gh[:, j]
            for team, opp, win, loss in [(r.home_team, r.away_team, hw, aw), (r.away_team, r.home_team, aw, hw)]:
                i = idx[team]
                row = {"match_id": r.match_id, "team": team,
                       "tbl_position": position[i], "tbl_points": pts[i], "tbl_played": gp[i],
                       "tbl_points_diff": pts[i] - pts[idx[opp]],
                       "tbl_position_diff": position[idx[opp]] - position[i],     # + = we are higher
                       "tbl_season_left": 1 - gp[i] / (2 * (T - 1))}
                for s in SPOTS:
                    inside = _in_spot(pos[:, i], T, s)
                    row[f"chance_{s}"] = chance[s][i]
                    ok = win.sum() >= cfg.MIN_SIMS_SWING and loss.sum() >= cfg.MIN_SIMS_SWING
                    row[f"swing_{s}"] = inside[win].mean() - inside[loss].mean() if ok else 0.0
                last = results[team][-cfg.FORM10_N:]
                n = len(last)
                row.update({"form10_n": n,
                            "form10_win": last.count("W") / n if n else np.nan,
                            "form10_draw": last.count("D") / n if n else np.nan,
                            "form10_loss": last.count("L") / n if n else np.nan,
                            "form10_ppg": (3 * last.count("W") + last.count("D")) / n if n else np.nan})
                out.append(row)

        for k, r in enumerate(today.itertuples(index=False)):                 # learn from today's results
            if not r.played:
                continue
            h, a = idx[r.home_team], idx[r.away_team]
            hs, as_ = r.home_score, r.away_score
            pts[h] += 3 if hs > as_ else (1 if hs == as_ else 0)
            pts[a] += 3 if as_ > hs else (1 if hs == as_ else 0)
            gd[h] += hs - as_; gd[a] += as_ - hs; gf[h] += hs; gf[a] += as_; gp[h] += 1; gp[a] += 1
            results[r.home_team].append("W" if hs > as_ else ("D" if hs == as_ else "L"))
            results[r.away_team].append("W" if as_ > hs else ("D" if hs == as_ else "L"))
        played_before |= (sm["day"] == day).to_numpy() & sm["played"].to_numpy()
    return out


def table_features(matches, style, seed=0):
    """Pre-match table, stakes and form for every (match_id, team) in `matches` (played or not).

    Columns (per team; the opponent's copy gets opp_ in features.assemble):
      tbl_position, tbl_points, tbl_played, tbl_points_diff (ours - theirs), tbl_position_diff (+ = we are higher),
      tbl_season_left (share of our league matches still to play)
      chance_title / chance_top4 / chance_top6 / chance_bottom3   simulated chance before kickoff
      swing_*     chance if we win this match - chance if we lose it (bottom3: negative = a win helps)
      form10_win / _draw / _loss / _ppg / _n   last 10 matches of this season (empty before the first match)
    """
    rng = np.random.default_rng(seed)
    lv = ["level_xg", "level_goals", "level_xg_against", "level_goals_against"]
    s = style[["match_id", "team"] + lv].merge(matches[["match_id", "kickoff_utc"]], on="match_id")
    s["day"] = s["kickoff_utc"].dt.normalize()
    out = []
    for (league, season), sm in matches.groupby(["league", "season"], sort=False):
        st = {t: g.sort_values("day").reset_index(drop=True)
              for t, g in s[s["match_id"].isin(sm["match_id"])].groupby("team")}
        out += _one_season(sm, st, league, season, rng)
    return pd.DataFrame(out)
