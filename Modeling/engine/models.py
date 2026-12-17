"""Models, walk-forward testing and explanations.

Walk-forward: the test season is cut into weeks (Friday to Thursday, all leagues together). To predict a week,
a model is trained on every match that kicked off before that week's first game (all earlier seasons + earlier
weeks of the test season, every league). Weeks rather than matchdays, because the leagues' matchdays fall on
different dates.
This is exactly what the app will do each week, so the test score is an honest preview.
"""
import warnings

import numpy as np
import pandas as pd
from sklearn.linear_model import PoissonRegressor
from sklearn.metrics import mean_absolute_error, mean_poisson_deviance, mean_squared_error, r2_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBRegressor

from . import config as cfg


# ------------------------------------------------------------------ feature sets and models
def variant_sets(groups):
    """Experiments: the stakes columns only where they matter (no position, points or last-10 form).
      +swing     the 8 swing columns as they are
      +swing(w)  swing x share of the season played (early-season swings shrink toward 0)
      +stakes(w) chances and swings x share of the season played"""
    base = groups["home"] + groups["referee"] + groups.get("league_id", [])
    style = base + groups["style"] + groups["levels"]
    players = style + groups["players"] + groups["matchups"]
    out = {}
    for name, cols in [("swing", "swing"), ("swing(w)", "swing_w"), ("stakes(w)", "stakes_w")]:
        out[f"style+{name}"] = style + groups[cols]
        out[f"style+players+{name}"] = players + groups[cols]
    return out


def feature_sets(groups, league=False):
    """Every set has home, referee and the league dummies (in_la_liga, in_serie_a).
    league=True adds the league-level features (this season's averages so far) to every set."""
    base = groups["home"] + groups["referee"] + groups.get("league_id", []) + (groups["league"] if league else [])
    return {
        "names":         base + groups["team_names"],
        "style+players": base + groups["style"] + groups["levels"] + groups["players"] + groups["matchups"],
        "style only":    base + groups["style"] + groups["levels"],
        "players only":  base + groups["players"] + groups["matchups"],
        # + table context: standing, stakes (chances and swings), last-10 form
        "style+context": base + groups["style"] + groups["levels"] + _context(groups),
        "style+players+context": base + groups["style"] + groups["levels"] + groups["players"]
                                 + groups["matchups"] + _context(groups),
    }


def _context(groups):
    return groups.get("table", []) + groups.get("stakes", []) + groups.get("form10", [])


def make_model(kind, alpha=0.1):
    if kind == "poisson":
        return make_pipeline(StandardScaler(), PoissonRegressor(alpha=alpha, max_iter=3000))
    if kind == "xgb":
        return XGBRegressor(**cfg.XGB_PARAMS)
    raise ValueError(kind)


def _fit_predict(kind, X_tr, y_tr, X_te, alpha):
    model = make_model(kind, alpha)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model.fit(X_tr, y_tr)
    return model, np.clip(model.predict(X_te), 1e-6, None)


# ------------------------------------------------------------------ metrics and baselines
def scores(y, p):
    p = np.clip(np.asarray(p, dtype=float), 1e-6, None)
    return {"MAE": mean_absolute_error(y, p), "RMSE": mean_squared_error(y, p) ** 0.5,
            "R2": r2_score(y, p), "deviance": mean_poisson_deviance(y, p)}


def baselines(rows, target):
    """team avg  = what this team usually does (its blended level)
    team vs opp = halfway between what we usually do and what the opponent usually allows"""
    lf = f"level_{cfg.LEVEL_FOR[target]}"
    la = f"opp_level_{cfg.LEVEL_AGAINST[target]}"
    return {"baseline: team avg": rows[lf], "baseline: team vs opp": (rows[lf] + rows[la]) / 2}


# ------------------------------------------------------------------ choosing the Poisson penalty
def tune_alpha(rows, target, features, test_season, train_mask=None):
    """Pick the Poisson penalty on the season BEFORE the test season (trained on the seasons before that),
    so the test season never influences the choice."""
    seasons = sorted(rows["season"].unique())
    val = seasons[seasons.index(test_season) - 1]
    pool = rows if train_mask is None else rows[train_mask]
    tr, va = pool[pool["season"] < val], pool[pool["season"] == val]
    y = cfg.TARGETS[target]
    dev = {}
    for a in cfg.POISSON_ALPHAS:
        _, p = _fit_predict("poisson", tr[features], tr[y], va[features], a)
        dev[a] = mean_poisson_deviance(va[y], p)
    return min(dev, key=dev.get), dev


# ------------------------------------------------------------------ walk-forward
def weeks(kickoff):
    """Week label (Friday to Thursday) of each kickoff: one walk-forward step."""
    return pd.to_datetime(kickoff).dt.tz_localize(None).dt.to_period("W-THU")


def walk_forward(rows, target, features, kind, test_season, alpha=0.1, retrain_every=1, train_mask=None):
    """Predictions for every row of the test season, training only on matches before each block of
    `retrain_every` weeks. train_mask (bool Series over rows): only these rows may be used for training
    (e.g. Premier League only)."""
    y = cfg.TARGETS[target]
    test = rows[rows["season"] == test_season]
    pool = rows if train_mask is None else rows[train_mask]
    wk = weeks(test["kickoff_utc"])
    order = sorted(wk.unique())
    preds = pd.Series(np.nan, index=test.index)
    for i in range(0, len(order), retrain_every):
        block = test[wk.isin(order[i:i + retrain_every])]
        cutoff = block["kickoff_utc"].min()
        train = pool[pool["kickoff_utc"] < cutoff]
        _, p = _fit_predict(kind, train[features], train[y], block[features], alpha)
        preds.loc[block.index] = p
    return preds


def evaluate(rows, groups, test_season, targets=None, sets=None, kinds=("poisson", "xgb"),
             retrain_every=1, verbose=True, league=False, train_mask=None, variants=False):
    """Every target x feature set x model, walk-forward through test_season.
    train_mask: rows allowed for training (None = every row given). To test on one league only, pass only
    that league's rows. Returns (scores table, predictions table, chosen Poisson alphas)."""
    targets = targets or list(cfg.TARGETS)
    fsets = feature_sets(groups, league)
    if variants:
        fsets.update(variant_sets(groups))
    sets = sets or list(fsets)
    test = rows[rows["season"] == test_season]
    keys = ["match_id", "league", "season", "matchday", "team", "opponent", "is_home"]
    results, preds, alphas = [], test[[k for k in keys if k in test]].copy(), {}

    for target in targets:
        y = test[cfg.TARGETS[target]]
        preds[f"{target}|actual"] = y
        for name, p in baselines(test, target).items():
            results.append({"target": target, "features": "-", "model": name, **scores(y, p)})
            preds[f"{target}|{name}"] = p
        for s in sets:
            feats = fsets[s]
            for kind in kinds:
                alpha = None
                if kind == "poisson":
                    alpha, _ = tune_alpha(rows, target, feats, test_season, train_mask)
                    alphas[(target, s)] = alpha
                p = walk_forward(rows, target, feats, kind, test_season, alpha, retrain_every, train_mask)
                results.append({"target": target, "features": s, "model": kind, **scores(y, p)})
                preds[f"{target}|{s}|{kind}"] = p
        if verbose:
            print(f"done: {target}")
    res = pd.DataFrame(results)
    res["n"] = len(test)
    base = res[res["model"] == "baseline: team vs opp"].set_index("target")["MAE"]
    res["MAE_vs_baseline_%"] = ((base.reindex(res["target"]).to_numpy() - res["MAE"]) / base.reindex(res["target"]).to_numpy() * 100)
    return res, preds, alphas


def scores_by_league(preds, res, baseline="baseline: team vs opp"):
    """Each league separately: the best model's MAE and its gain over the baseline, per target
    ('best' is chosen on all leagues together, as the app would use one model)."""
    out = []
    for t, g in res[res["features"] != "-"].groupby("target", sort=False):
        best = g.sort_values("MAE").iloc[0]
        col = f"{t}|{best['features']}|{best['model']}"
        for lg, p in preds.groupby("league"):
            y = p[f"{t}|actual"]
            m, b = scores(y, p[col])["MAE"], scores(y, p[f"{t}|{baseline}"])["MAE"]
            out.append({"target": t, "league": lg, "best model": f"{best['features']} / {best['model']}",
                        "baseline MAE": b, "model MAE": m, "vs baseline %": (b - m) / b * 100,
                        "n": len(p)})
    return pd.DataFrame(out).round(3)


def head_to_head(preds_a, preds_b, res_a, res_b, label_a, label_b, mask_a=None, mask_b=None, n_boot=2000, seed=0):
    """Compare two evaluations on the SAME matches (e.g. Premier League only: PL-only model vs pooled model).
    For each target takes each side's best model (by MAE on those matches) and bootstraps the matches.
    mask_*: rows of each predictions table to use (e.g. preds['league'] == 'Premier League')."""
    rng = np.random.default_rng(seed)
    pa = preds_a if mask_a is None else preds_a[mask_a]
    pb = preds_b if mask_b is None else preds_b[mask_b]
    pb = pb.set_index(["match_id", "team"]).loc[pa.set_index(["match_id", "team"]).index].reset_index()
    out = []
    for t in res_a["target"].unique():
        y = pa[f"{t}|actual"].to_numpy()

        def best(p, res):
            cands = [f"{t}|{r.features}|{r.model}" for r in res[(res["target"] == t) & (res["features"] != "-")].itertuples()]
            maes = {c: np.abs(p[c].to_numpy() - y).mean() for c in cands}
            c = min(maes, key=maes.get)
            return c, maes[c]
        ca, ma = best(pa, res_a)
        cb, mb = best(pb, res_b)
        base = np.abs(pa[f"{t}|baseline: team vs opp"].to_numpy() - y).mean()
        diff = pd.Series(np.abs(pa[ca].to_numpy() - y) - np.abs(pb[cb].to_numpy() - y)).groupby(pa["match_id"].to_numpy()).sum().to_numpy()
        wins = np.mean([diff[rng.integers(0, len(diff), len(diff))].sum() > 0 for _ in range(n_boot)])
        out.append({"target": t, "baseline MAE": base,
                    f"{label_a} MAE": ma, f"{label_a} model": ca.split("|", 1)[1],
                    f"{label_b} MAE": mb, f"{label_b} model": cb.split("|", 1)[1],
                    f"{label_a} vs baseline %": (base - ma) / base * 100,
                    f"{label_b} vs baseline %": (base - mb) / base * 100,
                    f"P({label_b} better)": wins})
    return pd.DataFrame(out).round(3)


def with_vs_without(preds, res, pairs=(("style only", "style+context"), ("style+players", "style+players+context"))):
    """Does adding a feature group help? For each target, model kind and (without, with) pair of feature sets:
    MAE of both, the change, and the bootstrap share of match resamples where 'with' is better.
    pairs: (without, with) feature-set names, e.g. ("style only", "style+swing(w)")."""
    out = []
    for t in res["target"].unique():
        for kind in res.loc[res["features"] != "-", "model"].unique():
            for a, b in pairs:
                ca, cb = f"{t}|{a}|{kind}", f"{t}|{b}|{kind}"
                if ca not in preds or cb not in preds:
                    continue
                y = preds[f"{t}|actual"]
                ma, mb = scores(y, preds[ca])["MAE"], scores(y, preds[cb])["MAE"]
                p = preds.assign(**{f"{t}|_without": preds[ca]})
                out.append({"target": t, "model": kind, "without": a, "with": b, "MAE without": ma, "MAE with": mb,
                            "change %": (ma - mb) / ma * 100,
                            "P(with better)": bootstrap_vs_baseline(p, t, cb, baseline="_without")})
    return pd.DataFrame(out).round(3)


def summary_table(res):
    """Best model per target next to the baselines and the team-names model."""
    out = []
    for t, g in res.groupby("target", sort=False):
        g = g.set_index(["features", "model"])
        best = g.drop(index=[("-", "baseline: team avg"), ("-", "baseline: team vs opp")]).sort_values("MAE").iloc[0]
        names = g.loc["names"].sort_values("MAE").iloc[0]
        out.append({"target": t,
                    "baseline MAE (team vs opp)": g.loc[("-", "baseline: team vs opp"), "MAE"],
                    "team-names MAE": names["MAE"],
                    "best MAE": best["MAE"], "best model": " / ".join(best.name),
                    "best R2": best["R2"], "best vs baseline %": best["MAE_vs_baseline_%"]})
    return pd.DataFrame(out).round(3)


def bootstrap_vs_baseline(preds, target, model_col, baseline="baseline: team vs opp", n_boot=2000, seed=0):
    """How sure are we that a model beats the baseline? Resample the test MATCHES (both teams together)
    with replacement and count how often the model's MAE is lower. ~50% = no real difference."""
    rng = np.random.default_rng(seed)
    y = preds[f"{target}|actual"].to_numpy()
    err_m = np.abs(preds[model_col].to_numpy() - y)
    err_b = np.abs(preds[f"{target}|{baseline}"].to_numpy() - y)
    diff = pd.Series(err_b - err_m).groupby(preds["match_id"].to_numpy()).sum().to_numpy()
    wins = np.array([diff[rng.integers(0, len(diff), len(diff))].sum() > 0 for _ in range(n_boot)])
    return wins.mean()


def certainty_table(preds, res):
    """For each target: best model, and the share of bootstrap resamples where it beats the baseline
    and where it beats the team-names model."""
    out = []
    for t, g in res[res["features"] != "-"].groupby("target", sort=False):
        best = g.sort_values("MAE").iloc[0]
        names = g[g["features"] == "names"].sort_values("MAE").iloc[0]
        col = f"{t}|{best['features']}|{best['model']}"
        names_col = f"{t}|names|{names['model']}"
        p = preds.assign(**{f"{t}|names_best": preds[names_col]})
        out.append({"target": t, "best model": f"{best['features']} / {best['model']}",
                    "P(beats baseline)": bootstrap_vs_baseline(preds, t, col),
                    "P(beats team names)": (bootstrap_vs_baseline(p, t, col, baseline="names_best")
                                            if best["features"] != "names" else np.nan)})
    return pd.DataFrame(out).round(3)


# ------------------------------------------------------------------ match level: the whole game
def _model_columns(preds, res, target):
    """{display name: prediction column} for one target, baselines first."""
    cols = {}
    for _, r in res[res["target"] == target].iterrows():
        if r["features"] == "-":
            cols[r["model"]] = f"{target}|{r['model']}"
        else:
            cols[f"{r['features']} / {r['model']}"] = f"{target}|{r['features']}|{r['model']}"
    return cols


def match_level(preds, res, baseline="baseline: team vs opp"):
    """Score every model on the MATCH, not on each team:

    total_*      home + away prediction vs home + away actual (e.g. total shots in the game)
    more_acc     share of matches where the model picked the team with more (ties in the real match left out)
    total_bias   average (predicted total - actual total): below 0 = the model expects too little
    edge_MAE     error on the difference home - away (how one-sided the game was)
    """
    out = []
    for target in res["target"].unique():
        cols = _model_columns(preds, res, target)
        side = preds.pivot_table(index="match_id", columns="is_home",
                                 values=[f"{target}|actual"] + list(cols.values()), aggfunc="first")
        act_h, act_a = side[(f"{target}|actual", 1)], side[(f"{target}|actual", 0)]
        act_tot, act_diff = act_h + act_a, act_h - act_a
        decided = act_diff != 0
        for name, c in cols.items():
            ph, pa = side[(c, 1)], side[(c, 0)]
            tot, diff = ph + pa, ph - pa
            s = scores(act_tot, tot)
            out.append({"target": target, "model": name,
                        "total_MAE": s["MAE"], "total_RMSE": s["RMSE"], "total_R2": s["R2"],
                        "total_bias": (tot - act_tot).mean(),
                        "more_acc": (np.sign(diff[decided]) == np.sign(act_diff[decided])).mean(),
                        "edge_MAE": mean_absolute_error(act_diff, diff),
                        "n_matches": len(side)})
    t = pd.DataFrame(out)
    base = t[t["model"] == baseline].set_index("target")["total_MAE"]
    t["total_MAE_vs_baseline_%"] = (base.reindex(t["target"]).to_numpy() - t["total_MAE"]) / base.reindex(t["target"]).to_numpy() * 100
    return t


def match_bootstrap(preds, target, model_col, baseline_col, n_boot=2000, seed=0):
    """Share of match resamples in which the model's error on the MATCH TOTAL is lower than the baseline's."""
    rng = np.random.default_rng(seed)
    g = preds.groupby("match_id")
    act = g[f"{target}|actual"].sum()
    diff = (np.abs(g[baseline_col].sum() - act) - np.abs(g[model_col].sum() - act)).to_numpy()
    return np.mean([diff[rng.integers(0, len(diff), len(diff))].sum() > 0 for _ in range(n_boot)])


def match_summary(preds, res, baseline="baseline: team vs opp"):
    """Per target: the baseline, the team-names model and the best model on MATCH TOTALS,
    with how sure we are that the best one beats the baseline."""
    t = match_level(preds, res, baseline)
    out = []
    for target, g in t.groupby("target", sort=False):
        g = g.set_index("model")
        models_only = g.drop(index=[m for m in g.index if m.startswith("baseline")])
        best = models_only.sort_values("total_MAE").iloc[0]
        names = models_only.loc[[m for m in models_only.index if m.startswith("names")]].sort_values("total_MAE").iloc[0]
        cols = _model_columns(preds, res, target)
        out.append({"target": target,
                     "avg actual total": preds.groupby("match_id")[f"{target}|actual"].sum().mean(),
                     "baseline total MAE": g.loc[baseline, "total_MAE"],
                     "team-names total MAE": names["total_MAE"],
                     "best total MAE": best["total_MAE"], "best model": best.name,
                     "best vs baseline %": best["total_MAE_vs_baseline_%"],
                     "P(beats baseline)": match_bootstrap(preds, target, cols[best.name], cols[baseline]),
                     "picks team with more (best)": best["more_acc"],
                     "picks team with more (baseline)": g.loc[baseline, "more_acc"]})
    return pd.DataFrame(out).round(3)


# ------------------------------------------------------------------ explanations
def poisson_effects(rows, target, features, alpha, train_until=None):
    """Fit Poisson on all rows (or rows before train_until) and return each feature's effect:
    exp(coef) = how much the prediction is multiplied when the feature goes up by one std."""
    d = rows if train_until is None else rows[rows["kickoff_utc"] < train_until]
    model, _ = _fit_predict("poisson", d[features], d[cfg.TARGETS[target]], d[features].head(1), alpha)
    coef = model[-1].coef_
    eff = pd.DataFrame({"feature": features, "coef": coef, "x_per_std": np.exp(coef)})
    eff["abs"] = eff["coef"].abs()
    return eff.sort_values("abs", ascending=False).drop(columns="abs").reset_index(drop=True)


def xgb_importance(rows, target, features):
    model, _ = _fit_predict("xgb", rows[features], rows[cfg.TARGETS[target]], rows[features].head(1), None)
    imp = model.get_booster().get_score(importance_type="gain")
    return (pd.Series(imp).reindex(features).fillna(0).sort_values(ascending=False)
              .rename("gain").to_frame().reset_index(names="feature"))
