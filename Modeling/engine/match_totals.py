"""A model trained directly on MATCH totals (home + away), one row per match.

The team-level models predict each side, and adding them gives a total. Here the model sees both teams
at once and learns the total itself. Some games are open at both ends and some are closed, and that
shows up in the total, not in either side.

Columns of the match table:
  everything from the HOME team's row (its style, the away team's style, both XIs, home matchups, referee, league)
  away_mu_*        the AWAY team's matchups (its attack against the home defence)
  away_level_*, away_opp_level_*   the away team's own levels and what the home team allows
  sum_level_*      home level + away level (what both teams usually produce)
  sum_allowed_*    what the home team allows + what the away team allows
  <target>         the match total (shots = home shots + away shots, ...)
  base_<target>    the baseline total: the two 'team vs opp' baselines added up
"""
import numpy as np
import pandas as pd

from . import config as cfg
from . import models


def match_table(rows, groups):
    """One row per match built from the two team rows. Returns (match rows, feature groups)."""
    targets = list(cfg.TARGETS.values())
    home = rows[rows["is_home"] == 1].set_index("match_id")
    away = rows[rows["is_home"] == 0].set_index("match_id")
    common = home.index.intersection(away.index)
    home, away = home.loc[common], away.loc[common]

    m = home.drop(columns=targets).rename(columns={c: f"home_{c}" for c in groups["matchups"]})
    for c in groups["matchups"]:
        m[f"away_{c}"] = away[c]

    level_for = [f"level_{v}" for v in cfg.LEVEL_FOR.values()]
    level_against = [f"opp_level_{v}" for v in cfg.LEVEL_AGAINST.values()]
    for c in level_for + level_against:
        m[f"away_{c}"] = away[c]
    sums = []
    for t in cfg.TARGETS:
        lf, la = f"level_{cfg.LEVEL_FOR[t]}", f"opp_level_{cfg.LEVEL_AGAINST[t]}"
        m[f"sum_level_{t}"] = home[lf] + away[lf]            # what both usually produce
        m[f"sum_allowed_{t}"] = home[la] + away[la]          # what each opponent usually allows
        m[f"base_{t}"] = (home[lf] + home[la]) / 2 + (away[lf] + away[la]) / 2
        m[cfg.TARGETS[t]] = home[cfg.TARGETS[t]] + away[cfg.TARGETS[t]]
        sums += [f"sum_level_{t}", f"sum_allowed_{t}"]
    m = m.reset_index()

    mgroups = {
        "referee":    groups["referee"],
        "league":     groups.get("league", []),
        "league_id":  groups.get("league_id", []),
        "style":      groups["style"],                       # home style_* + away style (opp_style_*)
        "levels":     groups["levels"] + [f"away_{c}" for c in level_for + level_against],
        "totals":     sums,
        "players":    groups["players"],                     # home xi_* + away xi (opp_xi_*)
        "matchups":   [f"home_{c}" for c in groups["matchups"]] + [f"away_{c}" for c in groups["matchups"]],
        "team_names": groups["team_names"],                  # team_ = home, opp_team_ = away
    }
    return m, mgroups


def feature_sets(mgroups, league=True):
    base = mgroups["referee"] + mgroups.get("league_id", []) + (mgroups["league"] if league else [])
    return {
        "names":         base + mgroups["team_names"],
        "style+players": base + mgroups["style"] + mgroups["levels"] + mgroups["totals"]
                         + mgroups["players"] + mgroups["matchups"],
        "style only":    base + mgroups["style"] + mgroups["levels"] + mgroups["totals"],
    }


def evaluate_totals(mrows, mgroups, test_season, targets=None, sets=None, kinds=("poisson", "xgb"),
                    retrain_every=1, league=True, verbose=False):
    """Walk-forward on match totals, the same way as the team models. Returns (scores, predictions)."""
    targets = targets or list(cfg.TARGETS)
    fsets = feature_sets(mgroups, league)
    sets = sets or list(fsets)
    test = mrows[mrows["season"] == test_season]
    preds = test[[c for c in ["match_id", "league", "season", "matchday", "team", "opponent"] if c in test]].rename(
        columns={"team": "home_team", "opponent": "away_team"}).copy()
    results = []
    for t in targets:
        y = test[cfg.TARGETS[t]]
        preds[f"{t}|actual"] = y
        preds[f"{t}|baseline"] = test[f"base_{t}"]
        results.append({"target": t, "model": "baseline (sum of team vs opp)", **models.scores(y, test[f"base_{t}"])})
        for s in sets:
            for kind in kinds:
                alpha = models.tune_alpha(mrows, t, fsets[s], test_season)[0] if kind == "poisson" else None
                p = models.walk_forward(mrows, t, fsets[s], kind, test_season, alpha, retrain_every)
                preds[f"{t}|direct {s} / {kind}"] = p
                results.append({"target": t, "model": f"direct {s} / {kind}", **models.scores(y, p)})
        if verbose:
            print("done:", t)
    return pd.DataFrame(results), preds


def team_sums(team_preds, team_res):
    """Match totals from a team-level evaluation (home + away prediction), in the same layout as
    evaluate_totals' predictions: one column per model, '<target>|<model>'."""
    out = None
    for t in team_res["target"].unique():
        cols = models._model_columns(team_preds, team_res, t)
        cols = {k: v for k, v in cols.items() if not k.startswith("baseline")}
        sums = team_preds.groupby("match_id")[[f"{t}|actual"] + list(cols.values())].sum()
        sums.columns = [f"{t}|actual"] + [f"{t}|{k}" for k in cols]
        out = sums if out is None else out.join(sums)
    return out


def build_totals(team_preds, team_res, team_preds_league, team_res_league, direct_preds):
    """One table per match with every way of predicting the total, and the candidate dict for compare()."""
    tot = direct_preds.set_index("match_id")
    s0 = team_sums(team_preds, team_res)
    s1 = team_sums(team_preds_league, team_res_league)
    s0.columns = [c.replace("|", "|team sum: ", 1) for c in s0.columns]
    s1.columns = [c.replace("|", "|team sum +league: ", 1) for c in s1.columns]
    tot = tot.join(s0.loc[:, ~s0.columns.str.endswith("actual")]).join(s1.loc[:, ~s1.columns.str.endswith("actual")])
    cands = {t: {c.split("|", 1)[1]: c for c in tot.columns
                 if c.startswith(t + "|") and not c.endswith(("|actual", "|baseline"))} for t in cfg.TARGETS}
    return tot, cands


def best_per_approach(cmp):
    """The best model of each approach (team sum / team sum +league / direct) per target."""
    c = cmp[cmp["approach"] != "baseline (sum of team vs opp)"].copy()
    c["family"] = np.select([c["approach"].str.startswith("team sum +league"),
                             c["approach"].str.startswith("team sum")],
                            ["team sum +league", "team sum"], "direct total model")
    best = c.sort_values("MAE").groupby(["target", "family"], sort=False).head(1)
    return best.pivot(index="target", columns="family", values="vs baseline %").reindex(list(cfg.TARGETS))


def compare(totals_preds, candidates, n_boot=2000, seed=0):
    """Score match-total predictions from different approaches side by side.

    totals_preds: one row per match_id with '<target>|actual', '<target>|baseline' and the candidate columns
    candidates:   {target: {display name: column}}
    """
    rng = np.random.default_rng(seed)
    out = []
    for t, cands in candidates.items():
        y = totals_preds[f"{t}|actual"]
        base = totals_preds[f"{t}|baseline"]
        base_mae = models.scores(y, base)["MAE"]
        out.append({"target": t, "approach": "baseline (sum of team vs opp)", **models.scores(y, base),
                    "bias": (base - y).mean(), "vs baseline %": 0.0, "P(beats baseline)": np.nan})
        for name, col in cands.items():
            p = totals_preds[col]
            s = models.scores(y, p)
            diff = (np.abs(base - y) - np.abs(p - y)).to_numpy()
            wins = np.mean([diff[rng.integers(0, len(diff), len(diff))].sum() > 0 for _ in range(n_boot)])
            out.append({"target": t, "approach": name, **s, "bias": (p - y).mean(),
                        "vs baseline %": (base_mae - s["MAE"]) / base_mae * 100, "P(beats baseline)": wins})
    return pd.DataFrame(out).drop(columns="deviance").round(3)
