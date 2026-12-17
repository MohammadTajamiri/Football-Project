"""Prediction engine for the match-preview app.

    from engine import config as cfg, features, models
    rows, groups, parts = features.build_dataset()
    res, preds, alphas = models.evaluate(rows, groups, cfg.TEST_SEASON)
"""
