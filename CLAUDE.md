# Football Project

Match-stat prediction for the Premier League, La Liga and Serie A (shots, shots on target, goals, accurate passes,
fouls, cards per team per match), a weekly-updated SQLite database, and a Streamlit app on top.
This is the owner's portfolio / learning project.

## How to work with the owner

- **Build first, then show the result** (the owner's preference: it's faster). Pick sensible defaults, build and
  test, then list the design choices you made in plain language so the owner can review and redirect.
- Ask beforehand only when a choice is blocking, costly to undo (changing the model's features, rewriting
  `football.db`), or contradicts a decision listed below.
- Explain choices in plain language (notebook markdown, captions in the app).
- Keep logic in importable modules (`Modeling/engine/`); notebooks and app views stay thin on top.
- Don't rework the Streamlit app or the team-style analytics unasked: the owner decides when (they plan to
  rethink team styles later).
- Test before changing the model: e.g. the possession adjustment was tested and the model stayed on raw stats.

## Setup

- Python 3.13 (Anaconda). `pip install -r requirements.txt`.
- Run the app: `cd Modeling && python -m streamlit run app/app.py`.
  First start rebuilds `Modeling/models/app_state.joblib` (~2.5 min; it is git-ignored, 175 MB).
- Update the database: the app's sidebar "Update database" panel, or `python DataBase/update_db.py`
  (`--dry-run` changes nothing). It works on a copy and keeps dated backups in `DataBase/backups/`.
- On Windows the default `python` may be 3.14 without packages: use the Anaconda one.
- Two machines (Windows PC + MacBook): `git pull` before starting, commit + push when done.
  `football.db` is a 58 MB binary: never edit it on both machines without syncing (conflicts can't be merged).

## Layout

- `DataBase/` – `football.db`, `update_db.py` (weekly updater: FotMob, FPL, football-data.co.uk, openfootball,
  Opta via pannadata), `backfill_opta.py`, `schema.sql`, `README.md`. `cache/`, `backups/`, `logs/` are git-ignored.
- `Modeling/engine/` – the engine:
  - `config.py` every setting; `data.py` loading; `team_style.py`; `player_form.py` (pre-match player ratings,
    single-match performance); `referees.py`; `table_context.py`; `features.py`; `models.py` (walk-forward,
    Friday–Thursday weeks); `match_totals.py`
  - `app_state.py` builds/loads the app state, predictions, over/under (negative binomial, k from walk-forward
    residuals, own k for match totals)
  - `drift.py` season-drift correction for over/under; `possession.py` possession adjustment;
    `overall.py` Overall ratings + bands; `squads.py` squad depth / weaknesses
- `Modeling/ModelBuilding.ipynb` – the explanatory notebook on top of the engine.
- `Modeling/app/` – Streamlit: `app.py` router → `sections/` (Prediction, Teams, Players) → `views/` (one script
  per tab; `common.section()` runs only the chosen tab). `common.get_state()` caches the state keyed on the
  joblib's modification time.
- `Notebooks/` – EDA, `PlayerEDA/player_ratings.py` (role weights used by the Overall ratings).

## Design decisions already made (don't silently change)

- One pooled model over the 3 leagues with a league column; Champions League excluded on purpose.
  Style, ratings and referees are computed within each league.
- One row = one team in one match. Team style = last-5 form blended with season identity (shrunk to last season),
  z-scored vs the league. Player ratings = last 5 matches shrunk toward last 20; percentiles within
  (league, season, position), or across all 3 leagues ("European").
- Models: baseline / Poisson / XGBoost compared with a walk-forward test.
- Overall (Player EDA method): bands <40 "Playing for their health", 40–60 Average, 60–70 Decent, 70–80 Good,
  80–90 Great, 90–100 Elite; wide midfielders not rated (KEEP_WIDE=False); change of ±3 = improved/worse.
- Possession adjustment (sigmoid, slope 0.025, on tackles won, interceptions, blocks, clearances, recoveries):
  rating tabs only, `PADJ_MODEL = False` (model stays raw after a test showed no consistent gain).
- Over/under: season-drift factor per league and stat (M0 = 100 team-rows), applied to over/under chances only,
  not to the model's point predictions.
- Squads: depth = Decent+ (60+) players per XI slot; weaknesses = attributes vs the league (bottom/top 5).

## Gotchas

- `pyarrow` must be ≥ 26: the Opta `shot_events` file is written with Arrow 26 and older pyarrow hard-crashes
  the updater (Windows exit code 3221226505).
- Streamlit `AppTest`: after a `segmented_control` is set via `session_state`, later `.set_value().run()` fails
  with "ValueError: content: ..." – a test-harness limit, not an app bug. Set session_state before the first
  `run()`, or test view scripts directly. Put `Modeling/app` on `sys.path` when testing.
- `Modeling/models/*.joblib` were pickled with scikit-learn 1.6.1 (pinned in requirements.txt).
