"""Every setting of the prediction engine in one place.

Change a value here (or in the notebook with `cfg.NAME = ...` before calling the builders)
and rebuild the features to see its effect.
"""
from pathlib import Path

# ------------------------------------------------------------------ paths
PROJECT = Path(__file__).resolve().parents[2]                # .../Football Project
DB_PATH = PROJECT / "DataBase" / "football.db"
FOOTBALL_DATA_DIR = PROJECT / "DataBase" / "external" / "football_data"   # E0_2324.csv ... (referees)
PLAYER_RATINGS_DIR = PROJECT / "Notebooks" / "PlayerEDA"     # your player_ratings.py (roles)

# domestic leagues used for training (Champions League left out for now)
LEAGUES = {1: "Premier League", 2: "La Liga", 3: "Serie A"}     # competition_id : name
COMPETITION_IDS = list(LEAGUES)
REFERENCE_LEAGUE = "Premier League"      # the league dummies are 'La Liga vs PL' and 'Serie A vs PL'

# ------------------------------------------------------------------ what we predict (one row = one team in one match)
# name used in the notebook : column in the team-match table
TARGETS = {
    "shots":           "shots",
    "shots_on_target": "shots_on_target",
    "goals":           "goals",
    "passes":          "passes",        # ACCURATE passes (own half + opp half): the only pass count
                                        # defined the same way in every season (FBref 2023/24 vs FotMob later)
    "fouls":           "fouls",
    "cards":           "cards",         # yellow + red
}

# ------------------------------------------------------------------ team style (what kind of team, before kickoff)
# Each trait is measured per match, then blended:   value = W_FORM * form  +  (1 - W_FORM) * identity
#   form     = average of the last FORM_N matches (shrunk toward identity when fewer than FORM_N)
#   identity = season-to-date average, shrunk toward last season's average with K_PREV matches of weight
#              (promoted teams: the average of the 3 teams relegated the season before)
# Then every team is z-scored against the other teams of the league on that day.
FORM_N = 5
W_FORM = 0.4
K_PREV = 8        # last season counts like 8 matches of this season
K_FORM = 2        # form with 1 match is pulled toward identity like 2 matches of identity

# trait name : how to compute it from the team-match table (columns prefixed opp_ are the opponent's numbers)
STYLE_TRAITS = {
    # --- possession / build-up
    "passes":          "passes",
    "pass_acc_pct":    "passes / passes_total * 100",
    "possession":      "possession_pct",
    "long_ball_pct":   "long_balls_total / passes_total * 100",
    "cross_pct":       "crosses_total / passes_total * 100",
    "dribbles":        "dribbles_attempted",
    # --- attack
    "shots":           "shots",
    "shots_on_target": "shots_on_target",
    "sot_pct":         "shots_on_target / shots * 100",
    "box_shot_pct":    "shots_inside_box / shots * 100",
    "xg":              "xg",
    "big_chances":     "big_chances",
    "box_touches":     "touches_opp_box",
    "corners":         "corners",
    "goals":           "goals",
    # --- defence: what kind of defending, and what it allows
    "def_actions":     "tackles_won + interceptions + blocks + clearances",
    "aerial_share":    "aerial_duels_total / (aerial_duels_total + ground_duels_total) * 100",
    "shots_against":   "opp_shots",
    "sot_against":     "opp_shots_on_target",
    "xg_against":      "opp_xg",
    "passes_allowed":  "opp_passes",       # few = pressing high / not letting the opponent play
    "goals_against":   "opp_goals",
    # --- discipline
    "fouls":           "fouls",
    "cards":           "cards",
    "fouls_drawn":     "opp_fouls",
    "cards_drawn":     "opp_cards",
}
# Raw (not z-scored) blended levels kept as features as well: the z-score says "more than other teams",
# the raw level says "how many".  For each target: what the team does, and what the opponent allows.
LEVEL_FOR = {"shots": "shots", "shots_on_target": "shots_on_target", "goals": "goals",
             "passes": "passes", "fouls": "fouls", "cards": "cards"}
LEVEL_AGAINST = {"shots": "shots_against", "shots_on_target": "sot_against", "goals": "goals_against",
                 "passes": "passes_allowed", "fouls": "fouls_drawn", "cards": "cards_drawn"}

# ------------------------------------------------------------------ player form (ratings before kickoff)
# Per player: sums over his last SHORT_N appearances, plus his last LONG_N appearances counted
# as K_MINUTES extra minutes ("last 5 shrunk toward last 20"). Then per-90 numbers, percentiles 1-99
# within (season, main position), and your attribute formula: average of the stat ratings, rated again.
SHORT_N = 5
LONG_N = 20
K_MINUTES = 450          # the long window weighs like 5 full extra matches
MIN_HISTORY_MINUTES = 180   # fewer minutes in the last LONG_N appearances -> no rating (filled with 50)
K_FINISH = 100           # same shrinkage as your finishing_adj
K_FINISH_MATCH = 1       # finishing in ONE match (report page): a light pull toward the average
MIN_MATCH_MINUTES = 45   # a single match is rated only with 45+ minutes

# Attributes for outfield players (your league-wide "(all)" set, penalties left out)
OUTFIELD_ATTRIBUTES = {
    "Shooting":     ["npg_90", "npxg_90", "shots_90", "box_touches_90"],
    "Finishing":    ["finishing_adj"],
    # xA left out: missing for ~half of La Liga / Serie A rows, so Creating means the same in every league
    "Creating":     ["chances_created_90", "assists_90", "crosses_acc_90"],
    "Dribbling":    ["dribbles_90", "fouled_90"],
    "Progression":  ["final_third_passes_90", "long_balls_acc_90", "final_third_share"],
    "Control":      ["touches_90", "passes_90", "pass_pct"],
    "Duels":        ["duel_win_pct", "ground_win_pct"],
    "Aerial":       ["aerials_won_90", "aerial_win_pct"],
    "Defending":    ["interceptions_90", "blocks_90", "clearances_90"],
    "Ball winning": ["tackles_won_90", "recoveries_90"],
    "Discipline":   ["fouls_90", "yellows_90"],
}
GK_ATTRIBUTES = {
    "Shot stopping": ["goals_prevented_90", "save_pct"],
    "Distribution":  ["long_balls_acc_90", "long_ball_pct"],
}
LOWER_IS_BETTER = {"fouls_90", "yellows_90"}

# Which attributes are averaged for each unit of the starting XI
UNIT_ATTRIBUTES = {
    "GK": ["Shot stopping", "Distribution"],
    "DF": ["Defending", "Aerial", "Duels", "Progression", "Creating", "Discipline"],
    "MF": ["Creating", "Progression", "Control", "Ball winning", "Duels", "Shooting", "Discipline"],
    "FW": ["Shooting", "Finishing", "Creating", "Dribbling", "Aerial", "Control"],
}

# Head-to-head matchups: (name, our unit/role, our attribute, their unit/role, their attribute)
# unit = GK/DF/MF/FW, or a role (Striker, Winger, Centre-back, Full-back); a role with nobody in it
# falls back to its unit.  Value = ours - theirs (positive = we have the edge).
MATCHUPS = [
    ("attack_vs_defence",     "FW",      "Shooting",    "DF",          "Defending"),
    ("wingers_vs_fullbacks",  "Winger",  "Dribbling",   "Full-back",   "Duels"),
    ("strikers_vs_centrebacks_air", "Striker", "Aerial", "Centre-back", "Aerial"),
    ("creators_vs_defence",   "MF",      "Creating",    "DF",          "Defending"),
    ("midfield_battle",       "MF",      "Control",     "MF",          "Ball winning"),
    ("shooters_vs_keeper",    "FW",      "Shooting",    "GK",          "Shot stopping"),
    ("their_dribblers_vs_our_discipline", "MF", "Discipline", "FW", "Dribbling"),
]

# ------------------------------------------------------------------ referee
K_REFEREE = 10           # a referee's average is pulled toward HIS league's average with 10 matches of weight
# Referee names: Premier League from football-data.co.uk (all seasons); La Liga / Serie A from football.db
# (only 2026/27 has names). A match without a referee gets its league's average.

# ------------------------------------------------------------------ table context: standing, stakes, form
# Before every match day the rest of the season is simulated N_SIMS times (table_context.py).
N_SIMS = 3000            # more = smoother chances, slower build
HOME_ADV = 1.11          # home goals x 1.11, away goals / 1.11 (about 1.55 v 1.25 goals per match)
DEFAULT_GOALS = 1.35     # goals per team per match when nothing is known yet (first day of the data)
MIN_SIMS_SWING = 30      # fewer simulations with a win (or a loss) than this -> swing = 0
FORM10_N = 10            # results window, this season only
# Point deductions (league, season, team, date applied, points taken; negative = points given back)
POINT_DEDUCTIONS = [
    ("Premier League", "2023/24", "Everton", "2023-11-17", 10),
    ("Premier League", "2023/24", "Everton", "2024-02-26", -4),          # reduced to -6 on appeal
    ("Premier League", "2023/24", "Everton", "2024-04-08", 2),           # second breach: -8 in total
    ("Premier League", "2023/24", "Nottingham Forest", "2024-03-18", 4),
]

# ------------------------------------------------------------------ league level (against season-to-season drift)
# league_<target> = the league's average per team per match THIS season before kickoff,
# pulled toward last season's average with K_LEAGUE team-matches of weight (~5 matchdays)
K_LEAGUE = 100

# ------------------------------------------------------------------ modelling
TEST_SEASON = "2026/27"          # walk-forward through this season, week by week (all leagues together)
EXTRA_TEST_SEASON = "2025/26"    # a second, larger check (3 x 380 matches)
MIN_TEAM_HISTORY = 3             # drop 2023/24 rows where a team has fewer earlier matches (no 2022/23 data)
POISSON_ALPHAS = [0.3, 1.0, 3.0, 10.0, 30.0, 100.0]   # bigger = stronger pull of every effect toward 0
XGB_PARAMS = dict(objective="count:poisson", n_estimators=500, learning_rate=0.03, max_depth=3,
                  min_child_weight=10, subsample=0.8, colsample_bytree=0.5, reg_lambda=5.0,
                  random_state=42, n_jobs=4)

# ------------------------------------------------------------------ possession adjustment (engine/possession.py)
PADJ_COLS = ["tackles_won", "interceptions", "blocks", "clearances", "recoveries"]
PADJ_SLOPE = 0.025               # StatsBomb's sigmoid uses 0.1; on this data that over-corrects, 0.025 makes
                                 # team Defending ranks unrelated to possession (2024/25-2026/27 check)
PADJ_RATINGS = True              # the app's rating tabs (Overall, Squad, Compare, Matchday Report)
PADJ_MODEL = False               # the model's player features: kept raw (Dec 2026 test: tiny gains in 2026/27,
                                 # none in 2025/26; exports/possession_adjustment_model_test.csv)

# ------------------------------------------------------------------ season-drift correction (engine/drift.py)
DRIFT_M0 = 100                   # over/under chances only: start as if 5 rounds (100 team-rows) showed no drift.
                                 # Dec 2026 test on 2026/27: calibration gap shots total 10.2 -> 4.7 pts, goals
                                 # 3.4 -> 1.6; point predictions stay uncorrected (MAE level, goals slightly worse)
