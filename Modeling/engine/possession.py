"""Possession-adjusted defensive actions (StatsBomb-style 'PAdj').

A team that keeps the ball faces fewer attacks, so its players make fewer tackles, interceptions, blocks,
clearances and recoveries per 90: raw counts make dominant teams look weak at defending.
Each match's count is multiplied by
    2 / (1 + exp(-PADJ_SLOPE * (own team's possession % - 50)))
StatsBomb uses a slope of 0.1 (x1.76 at 70%). In this data defensive actions fall only ~20% from 30% to 70%
possession, so 0.1 flips the bias (possession teams' defenders rank on top). PADJ_SLOPE = 0.025 (x1.24 at 70%,
x0.76 at 30%) is the strength at which teams' Defending ranks are unrelated to possession.
Win percentages (duels, aerials) are left as they are.
"""
import numpy as np

from . import config as cfg


def factor(possession_pct):
    return 2 / (1 + np.exp(-cfg.PADJ_SLOPE * (possession_pct - 50)))


def adjust(player_df, team_matches):
    """player_df with the defensive counts possession-adjusted (a copy) and the team's possession % added."""
    poss = team_matches[["match_id", "team_id", "possession_pct"]]
    d = player_df.drop(columns=["possession_pct"], errors="ignore").merge(poss, on=["match_id", "team_id"],
                                                                         how="left")
    f = factor(d["possession_pct"].fillna(50))
    for c in cfg.PADJ_COLS:
        d[c] = d[c] * f
    d.index = player_df.index
    return d
