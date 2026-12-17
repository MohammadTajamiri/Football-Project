"""Season-drift correction: when a league's numbers change from one season to the next (2026/27: more shots,
shots on target and goals in all three leagues), the model, which leans on earlier seasons, lags behind.

For each league and stat, before each week we look at the CURRENT season's earlier weeks only:
    factor = (actual so far + M0 * mean prediction) / (predicted so far + M0 * mean prediction)
M0 = how many team-rows of 'no drift' the correction starts from (it grows as the season gives evidence).
Early in the season factor ~ 1; after many rounds it follows the real gap. Never uses the week being predicted.
"""
import numpy as np
import pandas as pd

from . import models


def factors(past, target, m0):
    """One factor per row of `past` (walk-forward predictions: columns '<target>|pred', '<target>|actual')."""
    d = past[["league", "season", "kickoff_utc", f"{target}|pred", f"{target}|actual"]].copy()
    d.columns = ["league", "season", "kickoff_utc", "p", "a"]
    d["week"] = models.weeks(d["kickoff_utc"])
    wk = d.groupby(["league", "season", "week"])[["p", "a"]].agg(["sum", "count"])
    wk.columns = ["p", "n", "a", "n2"]
    wk = wk.drop(columns="n2").sort_index()
    g = wk.groupby(level=["league", "season"])
    before = g[["p", "a", "n"]].cumsum() - wk[["p", "a", "n"]]            # earlier weeks of the same season
    mean_p = (before["p"] / before["n"]).where(before["n"] > 0)
    prior = m0 * mean_p
    f = ((before["a"] + prior) / (before["p"] + prior)).where(before["n"] > 0, 1.0).fillna(1.0)
    return pd.Series(f.reindex(pd.MultiIndex.from_frame(d[["league", "season", "week"]])).to_numpy(), index=past.index)


def current_factors(past, season, m0, targets):
    """The factor for upcoming matches: every played week of the current season so far, per league."""
    out = {}
    s = past[past["season"] == season]
    for t in targets:
        for lg, d in s.groupby("league"):
            p, a, n = d[f"{t}|pred"].sum(), d[f"{t}|actual"].sum(), len(d)
            prior = m0 * p / n if n else 0
            out[(lg, t)] = float((a + prior) / (p + prior)) if n else 1.0
    return out
