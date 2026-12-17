"""What the Streamlit app needs, built once and saved to models/app_state.joblib.

    state = app_state.load_state()            # loads the saved state (builds it the first time)
    state = app_state.build_state()           # the app's 'Retrain' button: rebuild + refit + save
    pred  = app_state.predict_match(state, "Arsenal", "Chelsea", home_ids, away_ids, referee="M Oliver")

The models keep the choices made in ModelBuilding.ipynb (models/<target>.joblib: feature set, model type,
penalty). 'Retrain' refits those same choices on all played matches.
"""
import os
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from xgboost import DMatrix

os.environ.setdefault("LOKY_MAX_CPU_COUNT", "4")      # joblib asks Windows' missing wmic otherwise

from . import config as cfg
from . import features, models, overall, player_form, possession, referees

MODELS_DIR = Path(__file__).resolve().parents[1] / "models"
STATE_PATH = MODELS_DIR / "app_state.joblib"
TARGET_NAMES = {"shots": "Shots", "shots_on_target": "Shots on target", "goals": "Goals",
                "passes": "Accurate passes", "fouls": "Fouls", "cards": "Cards"}

# ------------------------------------------------------------------ formations (screen layout only)
# The model uses each player's MAIN position (GK/DF/MF/FW), as in training; the slot only places him on screen.
FORMATIONS = {
    "4-3-3":   ["GK", "LB", "CB", "CB", "RB", "CM", "CM", "CM", "LW", "ST", "RW"],
    "4-2-3-1": ["GK", "LB", "CB", "CB", "RB", "DM", "DM", "AM", "LW", "ST", "RW"],
    "4-4-2":   ["GK", "LB", "CB", "CB", "RB", "LM", "CM", "CM", "RM", "ST", "ST"],
    "4-1-4-1": ["GK", "LB", "CB", "CB", "RB", "DM", "LM", "CM", "CM", "RM", "ST"],
    "3-4-2-1": ["GK", "CB", "CB", "CB", "LWB", "CM", "CM", "RWB", "AM", "AM", "ST"],
    "3-5-2":   ["GK", "CB", "CB", "CB", "LWB", "CM", "CM", "CM", "RWB", "ST", "ST"],
    "3-4-3":   ["GK", "CB", "CB", "CB", "LWB", "CM", "CM", "RWB", "LW", "ST", "RW"],
    "5-4-1":   ["GK", "LWB", "CB", "CB", "CB", "RWB", "LM", "CM", "CM", "RM", "ST"],
}
SLOT_UNIT = {"GK": "GK", "LB": "DF", "CB": "DF", "RB": "DF", "LWB": "DF", "RWB": "DF", "DM": "MF", "CM": "MF",
             "AM": "MF", "LM": "MF", "RM": "MF", "LW": "FW", "RW": "FW", "ST": "FW"}


def _units(formation):
    s = pd.Series([SLOT_UNIT[x] for x in FORMATIONS[formation]]).value_counts()
    return tuple(int(s.get(u, 0)) for u in ["DF", "MF", "FW"])


# ------------------------------------------------------------------ build / load
def _load_specs():
    specs = {}
    for t in cfg.TARGETS:
        f = MODELS_DIR / f"{t}.joblib"
        if not f.exists():
            raise FileNotFoundError(f"{f} is missing: run ModelBuilding.ipynb (section 9) once to choose the models.")
        specs[t] = joblib.load(f)
    return specs


def _dispersion(y, mu):
    """Negative-binomial k from walk-forward residuals: var = mu + mu^2 / k (k = inf -> Poisson)."""
    excess = ((y - mu) ** 2 - mu).sum()
    return float((mu ** 2).sum() / excess) if excess > 0 else np.inf


def build_state(save=True, verbose=False, progress=None):
    """Rebuild every table from football.db, refit the chosen models on all played matches,
    make honest (walk-forward) predictions for past matches, and save it all."""
    say = progress or (lambda msg: print(msg) if verbose else None)
    say("Building features from football.db ...")
    rows, groups, parts = features.build_dataset(verbose=verbose)
    specs = _load_specs()
    fsets_team = models.feature_sets(groups)
    fsets_league = models.feature_sets(groups, league=True)
    seasons = sorted(rows["season"].unique())
    current = seasons[-1]

    say("Refitting the models on all played matches ...")
    fitted = {}
    for t, s in specs.items():
        feats = s["features"]
        m = models.make_model(s["kind"], s["alpha"])
        m.fit(rows[feats], rows[cfg.TARGETS[t]])
        fitted[t] = {**s, "model": m, "trained_until": str(rows["kickoff_utc"].max())}

    say("Walk-forward predictions for past matches (what the model said before kickoff) ...")
    past = rows[rows["season"].isin(seasons[-2:])][
        ["match_id", "league", "season", "matchday", "kickoff_utc", "team", "opponent", "is_home", "referee"]].copy()
    disp = {}
    for t, s in specs.items():
        p = pd.Series(np.nan, index=past.index)
        for season, every in [(seasons[-2], 4), (current, 1)]:
            pr = models.walk_forward(rows, t, s["features"], s["kind"], season, s["alpha"], every)
            p.loc[pr.index] = pr
        past[f"{t}|pred"] = p
        past[f"{t}|actual"] = rows.loc[past.index, cfg.TARGETS[t]]
        disp[t] = _dispersion(past[f"{t}|actual"], past[f"{t}|pred"])

    say("Current player ratings, squads and last line-ups ...")
    pdf = parts["player_df"]
    latest = player_form.latest_form(pdf)
    pf = parts["player_form"]

    say("Player pages: ratings in all leagues together, single-match scores ...")
    if cfg.PADJ_RATINGS and not cfg.PADJ_MODEL:
        pdf = possession.adjust(pdf, parts["team_matches"])               # rating tabs: possession-adjusted
    pre = player_form.player_form(pdf, return_stats=True)                 # pre-match, within league (+ per-90s)
    pre_all = player_form.player_form(pdf, scope="all")                    # pre-match, three leagues together
    attrs = list(cfg.OUTFIELD_ATTRIBUTES) + list(cfg.GK_ATTRIBUTES)
    player_history = pre.merge(pre_all[["match_id", "player_id"] + attrs], on=["match_id", "player_id"],
                               how="left", suffixes=("", " (all)"))
    match_perf = player_form.match_performance(pdf)
    match_perf["week"] = models.weeks(match_perf["kickoff_utc"]).astype(str)
    say("Season-to-date Overall ratings (your Player EDA method), per league and European ...")
    overall_t, overall_rounds = overall.overall_tables(pdf, parts["roles"], verbose=False)
    season_mins = pdf[pdf["season"] == current].groupby(["player_id", "team"])["minutes_played"].sum()
    squads = (latest[latest["season"] == current].reset_index()
              .merge(season_mins.rename("season_minutes").reset_index(), on=["player_id", "team"], how="left"))
    last_xi = {}
    starters = pf[(pf["is_starter"] == 1) & (pf["season"] == current)]
    for team, g in starters.groupby("team"):
        last = g[g["kickoff_utc"] == g["kickoff_utc"].max()]
        last_xi[team] = last["player_id"].tolist()

    state = dict(
        built_at=datetime.now().strftime("%Y-%m-%d %H:%M"), current_season=current,
        rows=rows, groups=groups, fsets=fsets_team, fsets_league=fsets_league, models=fitted, dispersion=disp,
        past=past, matches=parts["matches"], style=parts["style"], league=parts["league"],
        latest_form=latest, player_history=player_history, match_perf=match_perf, overall=overall_t, overall_rounds=overall_rounds, squads=squads, last_xi=last_xi,
        referee_table=referees.referee_table(parts["team_matches"], parts["matches"]),
        teams_all=sorted(set(rows["team"])),
        team_league=_team_league(parts["matches"], current),
        table=parts["table"],
        form_fill={c: float(rows[c].mean()) for c in features.FORM10[:4]},
    )
    if save:
        MODELS_DIR.mkdir(exist_ok=True)
        joblib.dump(state, STATE_PATH)
    say("Done.")
    return state


def _team_league(matches, season):
    m = matches[matches["season"] == season]
    return {**dict(zip(m["home_team"], m["league"])), **dict(zip(m["away_team"], m["league"]))}


def load_state():
    return joblib.load(STATE_PATH) if STATE_PATH.exists() else build_state()


# ------------------------------------------------------------------ fixtures, squads, line-ups
def leagues(state):
    return [lg for lg in cfg.LEAGUES.values() if lg in set(state["team_league"].values())]


def upcoming_fixtures(state, league=None):
    m = state["matches"]
    up = m[(~m["played"]) & (m["season"] == state["current_season"])].sort_values("kickoff_utc")
    if league is not None:
        up = up[up["league"] == league]
    return up[["match_id", "league", "matchday", "kickoff_utc", "home_team", "away_team"]]


def current_teams(state, league=None):
    return sorted(t for t, lg in state["team_league"].items() if league is None or lg == league)


def referee_options(state, league):
    """The league's referees (most matches first), with '<league> average' first."""
    t = state["referee_table"]
    t = t[t["league"] == league]
    avg = f"{league} average"
    return t.loc[[avg] + [r for r in t.index if r != avg]]


def squad(state, team):
    """Players who played for `team` this season (latest club), with their current ratings."""
    s = state["squads"]
    return s[s["team"] == team].sort_values(["main_position", "season_minutes"], ascending=[True, False])


def default_lineup(state, team):
    """(formation, list of player_id per slot): the team's last XI, laid out in the closest formation."""
    sq = squad(state, team).set_index("player_id")
    xi = [p for p in state["last_xi"].get(team, []) if p in sq.index]
    if len(xi) < 11:                                                  # top up with most-used squad players
        extra = sq.drop(index=xi, errors="ignore").sort_values("season_minutes", ascending=False).index
        xi += list(extra[: 11 - len(xi)])
    pos = sq.loc[xi, "main_position"]
    counts = tuple(int((pos == u).sum()) for u in ["DF", "MF", "FW"])
    formation = min(FORMATIONS, key=lambda f: sum(abs(a - b) for a, b in zip(_units(f), counts)))
    return formation, layout(state, team, xi, formation)


# preferred roles for each slot (best first); a slot takes the best-fitting player still free
SLOT_ROLES = {"LB": ["Full-back"], "RB": ["Full-back"], "LWB": ["Full-back"], "RWB": ["Full-back"],
              "CB": ["Centre-back"], "DM": ["Central"], "CM": ["Central", "Attacking"], "AM": ["Attacking"],
              "LM": ["Wide", "Attacking"], "RM": ["Wide", "Attacking"], "LW": ["Winger"], "RW": ["Winger"],
              "ST": ["Striker"], "GK": ["Goalkeeper"]}


def layout(state, team, player_ids, formation):
    """Place players in a formation's slots: matching role first, then same unit, then whoever is left."""
    sq = squad(state, team).set_index("player_id")
    xi = [p for p in player_ids if p is not None and p in sq.index]
    pos, role = sq.loc[xi, "main_position"], sq.loc[xi, "role"]
    slot_names = FORMATIONS[formation]
    slots, left = [None] * len(slot_names), list(xi)
    for rank in range(2):                                            # 1st and 2nd preferred role
        for i, slot in enumerate(slot_names):
            prefs = SLOT_ROLES.get(slot, [])
            if slots[i] is None and rank < len(prefs):
                pick = next((p for p in left if role[p] == prefs[rank] and pos[p] == SLOT_UNIT[slot]), None)
                if pick is not None:
                    slots[i] = pick; left.remove(pick)
    for i, slot in enumerate(slot_names):                            # same unit, any role
        if slots[i] is None:
            pick = next((p for p in left if pos[p] == SLOT_UNIT[slot]), None)
            if pick is not None:
                slots[i] = pick; left.remove(pick)
    for i in range(len(slots)):                                      # anyone left
        if slots[i] is None and left:
            slots[i] = left.pop(0)
    return slots


# ------------------------------------------------------------------ prediction
def _style_row(state, team, match_id):
    """The team's pre-match style for a fixture; for a made-up pairing, its next fixture (= current style)."""
    st = state["style"]
    row = st[(st["match_id"] == match_id) & (st["team"] == team)]
    if row.empty:
        up = upcoming_fixtures(state)
        nxt = up[(up["home_team"] == team) | (up["away_team"] == team)]
        mid = nxt["match_id"].iloc[0] if len(nxt) else st[st["team"] == team]["match_id"].iloc[-1]
        row = st[(st["match_id"] == mid) & (st["team"] == team)]
    return row.assign(match_id=match_id)


def _league_row(state, match_id, league):
    lg = state["league"]
    row = lg[lg["match_id"] == match_id]
    if row.empty:                                   # made-up pairing: the league's next fixture
        up = upcoming_fixtures(state, league)
        mids = up["match_id"] if len(up) else state["matches"].loc[state["matches"]["league"] == league, "match_id"]
        row = lg[lg["match_id"] == mids.iloc[0 if len(up) else -1]]
    return row.assign(match_id=match_id)


def _table_rows(state, home, away, match_id):
    """Table context for this pairing. A real fixture has its own rows (chances, swings of THIS match).
    A made-up pairing borrows each team's next-fixture row (its standing, chances and form now; the swing is
    that of its next real match) and recomputes the gaps between the two teams."""
    t = state["table"]
    rows = t[t["match_id"] == match_id]
    if len(rows) == 2:
        return rows
    m = state["matches"]
    out = []
    for team in (home, away):
        r = t[t["team"] == team].merge(m[["match_id", "kickoff_utc", "played"]], on="match_id")
        nxt = r[~r["played"]].sort_values("kickoff_utc")
        out.append((nxt if len(nxt) else r.sort_values("kickoff_utc")).iloc[[0]])
    rows = pd.concat(out).drop(columns=["kickoff_utc", "played"]).assign(match_id=match_id).reset_index(drop=True)
    for i, j in [(0, 1), (1, 0)]:
        rows.loc[i, "tbl_points_diff"] = rows.loc[i, "tbl_points"] - rows.loc[j, "tbl_points"]
        rows.loc[i, "tbl_position_diff"] = rows.loc[j, "tbl_position"] - rows.loc[i, "tbl_position"]
    return rows


def match_features(state, home, away, home_ids, away_ids, referee="League average", match_id=None):
    """Feature rows (home team first) for any pairing and any two XIs, in the training layout."""
    match_id = -1 if match_id is None else match_id
    league = state["team_league"][home]
    pairs = pd.DataFrame({"match_id": match_id, "league": league, "season": state["current_season"],
                          "team": [home, away], "opponent": [away, home], "is_home": [1, 0]})
    style = pd.concat([_style_row(state, home, match_id), _style_row(state, away, match_id)])
    lf = state["latest_form"]
    xi = pd.concat([lf.loc[ids].reset_index().assign(match_id=match_id, team=team)
                    for team, ids in [(home, home_ids), (away, away_ids)]])
    L = features.lineup_table(xi)
    rt = state["referee_table"]
    known = referee in rt.index and rt.loc[referee, "league"] == league
    ref = rt.loc[referee if known else f"{league} average"]
    refs = pd.DataFrame({"match_id": [match_id], "referee": [referee],
                         "ref_cards_pg": [ref["ref_cards_pg"]], "ref_fouls_pg": [ref["ref_fouls_pg"]]})
    rows, _ = features.assemble(pairs, style, L, refs)
    rows, _ = features.add_team_dummies(rows, state["teams_all"])
    rows, _ = features.add_league_dummies(rows)
    rows = rows.merge(_league_row(state, match_id, league), on="match_id", how="left")
    rows, _ = features.add_table_context(rows, _table_rows(state, home, away, match_id))
    for c, v in state.get("form_fill", {}).items():           # no match yet this season
        for col in (c, f"opp_{c}"):
            rows[col] = rows[col].fillna(v)
    return rows


def simulate(mu_home, mu_away, k, n=20000, seed=0):
    """Draw both teams' numbers (negative binomial with the walk-forward spread) and summarise."""
    rng = np.random.default_rng(seed)

    def draw(mu):
        if not np.isfinite(k):
            return rng.poisson(mu, n)
        return rng.negative_binomial(k, k / (k + mu), n)

    h, a = draw(mu_home), draw(mu_away)
    q = lambda x: (int(np.percentile(x, 10)), int(np.percentile(x, 90)))
    return {"home": mu_home, "away": mu_away, "total": mu_home + mu_away,
            "p_home_more": (h > a).mean(), "p_equal": (h == a).mean(), "p_away_more": (a > h).mean(),
            "home_range": q(h), "away_range": q(a), "total_range": q(h + a)}


def predict_match(state, home, away, home_ids, away_ids, referee="League average", match_id=None):
    """Predictions, ranges and 'who has more' for every target. Returns (summary table, feature rows)."""
    X = match_features(state, home, away, home_ids, away_ids, referee, match_id)
    out = []
    for t, m in state["models"].items():
        mu = np.clip(m["model"].predict(X[m["features"]]), 1e-6, None)
        sim = simulate(mu[0], mu[1], state["dispersion"][t])
        avg_total = 2 * float(X[f"league_{t}"].iloc[0])
        out.append({"target": t, "label": TARGET_NAMES[t], **sim, "league_avg_total": avg_total})
    return pd.DataFrame(out), X


# ------------------------------------------------------------------ over / under
def ou_params(state):
    """What the over/under chances use, worked out once per loaded state:
      past_adj   : walk-forward predictions with the season-drift correction (engine/drift.py, M0 = cfg.DRIFT_M0)
      k, k_total : negative-binomial spread of the corrected predictions, for team lines and match totals
                   (totals get their own spread: both teams' numbers move together)
      factor     : the correction for upcoming matches, per (league, stat)"""
    if "ou" not in state:
        from . import drift
        past, targets = state["past"].copy(), list(state["models"])
        for t in targets:
            past[f"{t}|pred"] = past[f"{t}|pred"] * drift.factors(past, t, cfg.DRIFT_M0)
        h = past[past["is_home"] == 1].set_index("match_id")
        a = past[past["is_home"] == 0].set_index("match_id").loc[h.index]
        state["ou"] = dict(
            past_adj=past,
            k={t: _dispersion(past[f"{t}|actual"], past[f"{t}|pred"]) for t in targets},
            k_total={t: _dispersion(h[f"{t}|actual"] + a[f"{t}|actual"], h[f"{t}|pred"] + a[f"{t}|pred"])
                     for t in targets},
            factor=drift.current_factors(past.assign(**{f"{t}|pred": state["past"][f"{t}|pred"] for t in targets}),
                                         state["current_season"], cfg.DRIFT_M0, targets))
    return state["ou"]


def prob_over_under(mu, k, line):
    """(P(X > line), P(X < line)) for a negative binomial with mean mu and k (k = inf -> Poisson).
    With an X.5 line the two add up to 1; with a whole-number line the rest is 'exactly line'."""
    from scipy import stats
    dist = stats.poisson(mu) if not np.isfinite(k) else stats.nbinom(k, k / (k + mu))
    return float(dist.sf(np.floor(line))), float(dist.cdf(np.ceil(line) - 1))


def over_under(state, summary, target, side, direction, line, league):
    """side: 'home', 'away' or 'total'; direction: 'Over' or 'Under'.
    The model's prediction times this season's drift factor for the league. Returns (probability, mean used)."""
    ou = ou_params(state)
    r = summary.set_index("target").loc[target]
    mu = float(r[side]) * ou["factor"].get((league, target), 1.0)
    k = ou["k_total"][target] if side == "total" else ou["k"][target]
    over, under = prob_over_under(mu, k, line)
    return (over if direction == "Over" else under), mu


# ------------------------------------------------------------------ explanations
TRAIT_TEXT = {
    "passes": "pass volume", "pass_acc_pct": "pass accuracy", "possession": "possession",
    "long_ball_pct": "long-ball share", "cross_pct": "crossing share", "dribbles": "dribbling",
    "shots": "shot volume", "shots_on_target": "shots on target", "sot_pct": "shot accuracy",
    "box_shot_pct": "share of shots from the box", "xg": "xG created", "big_chances": "big chances",
    "box_touches": "touches in the box", "corners": "corners", "goals": "goals scored",
    "def_actions": "defensive actions", "aerial_share": "aerial duels share", "shots_against": "shots allowed",
    "sot_against": "shots on target allowed", "xg_against": "xG allowed", "passes_allowed": "passes allowed",
    "goals_against": "goals conceded", "fouls": "fouling", "cards": "cards", "fouls_drawn": "fouls drawn",
    "cards_drawn": "cards drawn",
}
UNIT_TEXT = {"GK": "keeper", "DF": "defenders", "MF": "midfielders", "FW": "forwards"}


def feature_label(name, team, opp, value=None):
    """Plain words for a feature, from the point of view of `team`."""
    if name == "is_home":
        return f"{team} at home" if value != 0 else f"{team} away from home"
    if name.startswith("opp_style_"):
        return f"{opp}'s {TRAIT_TEXT.get(name[10:], name[10:])} (style)"
    if name.startswith("style_"):
        return f"{team}'s {TRAIT_TEXT.get(name[6:], name[6:])} (style)"
    if name.startswith("opp_level_"):
        return f"{opp}'s usual {TRAIT_TEXT.get(name[10:], name[10:])}"
    if name.startswith("level_"):
        return f"{team}'s usual {TRAIT_TEXT.get(name[6:], name[6:])}"
    for prefix, who in [("opp_xi_", opp), ("xi_", team)]:
        if name.startswith(prefix):
            rest = name[len(prefix):]
            if rest.startswith("n_"):
                return f"{who}: number of {UNIT_TEXT[rest[2:]]} in the XI"
            if rest == "new_share":
                return f"{who}: share of starters without recent minutes"
            unit, attr = rest.split("_", 1)
            return f"{who} {UNIT_TEXT[unit]}' {attr}"
    if name.startswith("mu_"):
        for mname, og, oa, tg, ta in cfg.MATCHUPS:
            if name == f"mu_{mname}":
                return f"matchup: {team} {og} {oa} vs {opp} {tg} {ta}"
    if name.startswith("ref_"):
        return "referee's " + ("cards" if "cards" in name else "fouls") + " per match"
    if name.startswith("league_"):
        return f"league average {name[7:]} this season"
    if name.startswith("w_"):
        return feature_label(name[2:], team, opp, value) + " (weighted by season played)"
    spots = {"title": "the title", "top4": "a top-4 finish", "top6": "a top-6 finish", "bottom3": "relegation (bottom 3)"}
    for prefix, who in [("opp_", opp), ("", team)]:
        rest = name[len(prefix):] if name.startswith(prefix) else None
        if rest is None:
            continue
        if rest.startswith("chance_"):
            return f"{who}'s chance of {spots[rest[7:]]}"
        if rest.startswith("swing_"):
            return f"what this match means for {who}: {spots[rest[6:]]}"
        if rest.startswith("form10_"):
            return f"{who}'s last-10 {dict(win='win rate', draw='draw rate', loss='loss rate', ppg='points per game', n='matches played').get(rest[7:], rest[7:])}"
        if rest.startswith("tbl_"):
            return f"{who}: " + dict(tbl_position="league position", tbl_points="points",
                                    tbl_points_diff=f"points gap to {opp if who == team else team}",
                                    tbl_position_diff=f"places above {opp if who == team else team}",
                                    tbl_season_left="share of season left").get(rest, rest)
    if name.startswith("in_"):
        return "playing in " + name[3:].replace("_", " ").title().replace("Serie A", "Serie A")
    return name


def explain(state, target, X, side=0, top=5):
    """The features that moved this team's prediction most, as % effects (multiplicative, log-scale model)."""
    m = state["models"][target]
    feats, model = m["features"], m["model"]
    x = X[feats].iloc[[side]]
    if m["kind"] == "poisson":
        scaler, reg = model[0], model[-1]
        contrib = (x.to_numpy()[0] - scaler.mean_) / scaler.scale_ * reg.coef_
    else:
        contrib = model.get_booster().predict(DMatrix(x), pred_contribs=True)[0][:-1]
    team, opp = X["team"].iloc[side], X["opponent"].iloc[side]
    s = pd.Series(contrib, index=feats)
    s = s.reindex(s.abs().sort_values(ascending=False).index).head(top)
    return pd.DataFrame({"feature": s.index, "why": [feature_label(f, team, opp, x[f].iloc[0]) for f in s.index],
                         "effect_%": (np.exp(s.to_numpy()) - 1) * 100})


def matchup_edges(X, side=0):
    """The matchup features for one side: positive = that team has the edge."""
    team, opp = X["team"].iloc[side], X["opponent"].iloc[side]
    rows = []
    for name, og, oa, tg, ta in cfg.MATCHUPS:
        rows.append({"matchup": f"{team} {og} {oa}  vs  {opp} {tg} {ta}", "edge": X[f"mu_{name}"].iloc[side]})
    return pd.DataFrame(rows).sort_values("edge", key=abs, ascending=False)
