"""Shared by every page: load the engine once, the sidebar (database update + retrain), colours."""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

os.environ.setdefault("LOKY_MAX_CPU_COUNT", "4")
ROOT = Path(__file__).resolve().parents[1]            # .../Modeling
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st                                  # noqa: E402
from engine import app_state as A                       # noqa: E402
from engine import config as cfg                        # noqa: E402

HOME, AWAY, GREY = "#257de0", "#ec4647", "#b0b0b0"
DB_DIR = cfg.DB_PATH.parent
UPDATER = DB_DIR / "update_db.py"                       # your weekly updater (see DataBase/README.md)
COMPETITIONS = {"PL": "Premier League", "LALIGA": "La Liga", "SERIEA": "Serie A", "UCL": "Champions League"}


@st.cache_resource(show_spinner="Loading the engine ...", max_entries=1)
def _load_state(stamp):
    return A.load_state()


def get_state():
    """The saved engine state; reloaded automatically when models/app_state.joblib changes (e.g. rebuilt in the
    notebook)."""
    stamp = A.STATE_PATH.stat().st_mtime if A.STATE_PATH.exists() else None
    return _load_state(stamp)


def _retrain():
    box = st.sidebar.empty()
    with st.spinner("Retraining ..."):
        A.build_state(progress=lambda msg: box.write(msg))
    _load_state.clear()


def _last_update():
    """(time, report) of the updater's newest log in DataBase/logs, or None."""
    logs = sorted((DB_DIR / "logs").glob("update_*.json"), key=lambda p: p.stat().st_mtime)
    if not logs:
        return None
    try:
        report = json.loads(logs[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    return datetime.fromtimestamp(logs[-1].stat().st_mtime), report


def _run_updater(competitions, dry_run, no_opta, log_box):
    """Run update_db.py with this app's Python, streaming its output. Returns the exit code."""
    cmd = [sys.executable, "-u", str(UPDATER), "--db", str(cfg.DB_PATH), "--competitions", ",".join(competitions)]
    if dry_run:
        cmd.append("--dry-run")
    if no_opta:
        cmd.append("--no-opta")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    lines = []
    with subprocess.Popen(cmd, cwd=DB_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace", env=env) as proc:
        for line in proc.stdout:
            lines.append(line.rstrip())
            log_box.code("\n".join(lines[-25:]), language=None)
    return proc.returncode


def update_panel():
    """Sidebar panel: update football.db with DataBase/update_db.py, then (optionally) retrain."""
    with st.sidebar.expander("Update database"):
        if not UPDATER.exists():
            st.warning(f"update_db.py not found in {DB_DIR}")
            return
        last = _last_update()
        if last:
            when, report = last
            mode = " (dry run)" if report.get("dry_run") else ""
            st.caption(f"Last update run: {when:%d %b %Y %H:%M}{mode}")
            for comp, r in (report.get("competitions") or {}).items():
                if isinstance(r, dict):
                    st.caption(f"{comp}: {r.get('status', '?')}, latest result {r.get('latest_result', '?')}")
        comps = st.multiselect("Competitions", list(COMPETITIONS), default=list(COMPETITIONS),
                               format_func=COMPETITIONS.get)
        dry_run = st.checkbox("Dry run (check only, change nothing)", value=False)
        no_opta = st.checkbox("Skip Opta (saves the ~600 MB download; fewer stats outside the PL)", value=False)
        retrain = st.checkbox("Retrain the app afterwards", value=True, disabled=dry_run)
        st.caption("Takes 3-6 minutes plus the Opta download. Close DB Browser or anything else that has "
                   "football.db open. The updater keeps a backup in DataBase/backups.")
        if st.button("Run update", type="primary", disabled=not comps):
            log_box = st.empty()
            with st.spinner("Updating football.db ..."):
                code = _run_updater(comps, dry_run, no_opta, log_box)
            if code == 0:
                st.success("Dry run finished: nothing changed." if dry_run else "Database updated.")
            elif code == 1:
                st.warning("Finished, but a competition failed or the database was locked. See the log above "
                           "and DataBase/logs; the other competitions were updated.")
            else:
                st.error(f"The updater stopped with exit code {code}. See the log above.")
                return
            if retrain and not dry_run:
                _retrain()
                st.rerun()


def sidebar():
    state = get_state()
    m = state["matches"]
    last = m.loc[m["played"], "kickoff_utc"].max()
    st.sidebar.markdown(f"**Season {state['current_season']}**  \nMatches up to **{last:%d %b %Y}**  \n"
                        f"Models built {state['built_at']}")
    update_panel()
    if st.sidebar.button("Retrain from football.db", help="Rebuild every rating, style, table simulation and "
                                                          "model from the database (about 3-4 minutes)."):
        _retrain()
        st.rerun()
    st.sidebar.caption("Predictions come from earlier matches only: team style (last 5 + season + last season), "
                       "the starting XIs' current ratings, matchups, the referee and what is at stake in the table.")
    return state


VIEWS = Path(__file__).resolve().parent / "views"


def section(title, tabs):
    """A section page: sidebar, title, a tab bar, then ONLY the chosen tab's script runs
    (st.tabs would run every tab on every click, e.g. recompute Match Preview while you browse another tab).
    tabs: {tab label: script name in app/views}."""
    import runpy
    sidebar()
    st.title(title)
    names = list(tabs)
    choice = st.segmented_control("Tab", names, default=names[0], key=f"tab_{title}", label_visibility="collapsed")
    if choice is None:                                   # clicking the selected tab again un-selects it
        choice = names[0]
    runpy.run_path(str(VIEWS / tabs[choice]), run_name="__main__")
