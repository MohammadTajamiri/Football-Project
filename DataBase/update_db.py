#!/usr/bin/env python3
"""
Weekly updater for football.db (FotMob-style football database).

Rebuilds the CURRENT season (2026/27 now; it switches automatically every July) of the Premier League, La Liga,
Serie A and the Champions League: fixtures and results, team match stats, player match stats, goal and substitution
timelines, shot maps, momentum and league tables after every matchday. Older seasons are never touched.

    python update_db.py                                   # football.db next to this script
    python update_db.py --db "D:/data/football.db"        # any other location
    python update_db.py --dry-run                         # do everything, change nothing, print the report
    python update_db.py --fdorg-key YOUR_KEY              # full Champions League (free key, football-data.org)

Sources (all public, no login):
  Premier League    FotMob match + player stats and shot maps (FPL-Elo-Insights on GitHub, updated daily)
                    official Fantasy Premier League data (vaastav on GitHub, and FPL-Elo-Insights)
                    football-data.co.uk (results, half-time, referee, shots/corners/fouls/cards), openfootball
  La Liga, Serie A  football-data.co.uk + openfootball: results, half-time, team match stats, tables
  Champions League  football-data.org (optional free key) or openfootball for the full competition, plus FotMob
                    match + player stats for English clubs.
  All three         Opta (pannadata project on GitHub): player and team match stats, line-ups, formations, shot
                    maps with xG / xGOT, goals with assists, cards and substitutions with minutes, referees; also new
                    results and Champions League fixtures when the other sources are behind.

Safety: the update runs on a copy of the database which replaces the original only after every check passes
(a dated backup is kept in backups/). A competition is only replaced when the new data is at least as complete as
what the database already has, so a source that is down or behind never wipes data. Match ids stay the same
between runs.

Requires Python 3.9+, pandas and pyarrow (on Windows also: pip install tzdata). Logs: logs/ next to the database.
"""
import argparse
import collections
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from difflib import SequenceMatcher
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

import warnings

import pandas as pd

warnings.filterwarnings("ignore", category=pd.errors.PerformanceWarning)

VERSION = "1.3"
log = logging.getLogger("update_db")

# =============================================================================
# Configuration
# =============================================================================
COMPS = {  # competition_id in football.db
    "PL": dict(cid=1, name="Premier League", country="England", of="en.1", fd="E0", fd_mirror="premier-league", tz="Europe/London", rule="pl", fdorg="PL"),
    "LALIGA": dict(cid=2, name="La Liga", country="Spain", of="es.1", fd="SP1", fd_mirror="la-liga", tz="Europe/Madrid", rule="h2h", fdorg="PD"),
    "SERIEA": dict(cid=3, name="Serie A", country="Italy", of="it.1", fd="I1", fd_mirror="serie-a", tz="Europe/Rome", rule="h2h", fdorg="SA"),
    "UCL": dict(cid=4, name="Champions League", country="Europe", tz="Europe/Paris", rule="uefa", fdorg="CL"),
}
RAW = "https://raw.githubusercontent.com"
ELO_REPO = f"{RAW}/olbauday/FPL-Elo-Insights/main/data"
FPL_REPO = f"{RAW}/vaastav/Fantasy-Premier-League/master/data"
OF_REPO = f"{RAW}/openfootball/football.json/master"
OF_UCL = f"{RAW}/openfootball/champions-league/master"
FD_URL = "https://www.football-data.co.uk/mmz4281/{code}/{div}.csv"
FD_MIRROR = f"{RAW}/datasets/football-datasets/main/datasets/{{lg}}/season-{{code}}.csv"
FDORG = "https://api.football-data.org/v4/competitions/{comp}/matches?season={year}"
OPTA_REL = "https://github.com/peteowen1/pannadata/releases/download/opta-latest"   # Opta data, the provider behind FotMob
OPTA_COMP = {"PL": "EPL", "LALIGA": "La_Liga", "SERIEA": "Serie_A", "UCL": "UCL"}
# player_match_stats column <- Opta player stat. Used only where FotMob left the cell empty (FotMob omits zeros and,
# for 2026/27, does not publish some stats at all).
OPTA_FILL = {
    "big_chances_missed": lambda o: o["bigChanceMissed"], "dribbles_succeeded": lambda o: o["wonContest"],
    "dribbles_attempted": lambda o: o["totalContest"], "tackles_total": lambda o: o["totalTackle"], "tackles_won": lambda o: o["wonTackle"],
    "offsides": lambda o: o["totalOffside"], "corners": lambda o: o["cornerTaken"], "possession_lost": lambda o: o["possLostAll"],
    "crosses_total": lambda o: o["totalCross"], "crosses_accurate": lambda o: o["accurateCross"], "long_balls_total": lambda o: o["totalLongBalls"],
    "long_balls_accurate": lambda o: o["accurateLongBalls"], "passes_total": lambda o: o["totalPass"], "passes_accurate": lambda o: o["accuratePass"],
    "passes_final_third": lambda o: o["successfulFinalThirdPasses"], "shots_total": lambda o: o["totalScoringAtt"],
    "shots_on_target": lambda o: o["ontargetScoringAtt"], "headed_clearances": lambda o: o["headClearance"], "clearances": lambda o: o["totalClearance"],
    "interceptions": lambda o: o["interception"], "blocks": lambda o: o["outfielderBlock"], "recoveries": lambda o: o["ballRecovery"],
    "dribbled_past": lambda o: o["challengeLost"], "was_fouled": lambda o: o["wasFouled"], "fouls_committed": lambda o: o["fouls"],
    "aerial_duels_won": lambda o: o["aerialWon"], "aerial_duels_total": lambda o: o["aerialWon"] + o["aerialLost"], "duels_won": lambda o: o["duelWon"],
    "duels_lost": lambda o: o["duelLost"], "ground_duels_won": lambda o: o["duelWon"] - o["aerialWon"],
    "ground_duels_total": lambda o: o["duelWon"] + o["duelLost"] - o["aerialWon"] - o["aerialLost"], "touches": lambda o: o["touches"],
    "touches_opp_box": lambda o: o["touchesInOppBox"], "chances_created": lambda o: o["totalAttAssist"], "dispossessed": lambda o: o["dispossessed"],
    "goals": lambda o: o["goals"], "assists": lambda o: o["goalAssist"],
}
OPTA_GK_FILL = {"saves": lambda o: o["saves"], "saves_inside_box": lambda o: o["savedIbox"], "punches": lambda o: o["punches"],
                "high_claims": lambda o: o["goodHighClaim"], "sweeper_actions": lambda o: o["totalKeeperSweeper"],
                "goals_conceded": lambda o: o["goalsConceded"]}
OPTA_POS = {"Goalkeeper": "GK", "Defender": "DF", "Wing Back": "DF", "Midfielder": "MF", "Defensive Midfielder": "MF",
            "Attacking Midfielder": "MF", "Forward": "FW", "Striker": "FW"}

NEW_COLUMNS = {  # added to the schema when FotMob started publishing them (2026/27)
    "player_match_stats": ["corners", "distance_covered", "walking_distance", "running_distance", "sprinting_distance",
                           "number_of_sprints", "top_speed"],
    "team_match_stats": ["distance_covered", "walking_distance", "running_distance", "sprinting_distance",
                         "number_of_sprints", "top_speed"],
}
PMS_COLS = {  # FotMob player stat -> player_match_stats column
    "minutes_played": "minutes_played", "goals": "goals", "assists": "assists", "total_shots": "shots_total", "xg": "xg",
    "xa": "xa", "xgot": "xgot", "shots_on_target": "shots_on_target", "successful_dribbles": "dribbles_succeeded",
    "big_chances_missed": "big_chances_missed", "touches_opposition_box": "touches_opp_box", "touches": "touches",
    "accurate_passes": "passes_accurate", "chances_created": "chances_created", "final_third_passes": "passes_final_third",
    "accurate_crosses": "crosses_accurate", "accurate_long_balls": "long_balls_accurate", "tackles_won": "tackles_won",
    "interceptions": "interceptions", "recoveries": "recoveries", "blocks": "blocks", "clearances": "clearances",
    "headed_clearances": "headed_clearances", "dribbled_past": "dribbled_past", "duels_won": "duels_won",
    "duels_lost": "duels_lost", "ground_duels_won": "ground_duels_won", "aerial_duels_won": "aerial_duels_won",
    "was_fouled": "was_fouled", "fouls_committed": "fouls_committed", "saves": "saves", "goals_conceded": "goals_conceded",
    "xgot_faced": "xgot_faced", "goals_prevented": "goals_prevented", "sweeper_actions": "sweeper_actions",
    "offsides": "offsides", "high_claim": "high_claims", "tackles": "tackles_total", "penalties_scored": "penalty_goals",
    "penalties_missed": "penalties_missed", "dispossessed": "dispossessed", "saves_inside_box": "saves_inside_box",
    "defensive_contributions": "defensive_contributions", "corners": "corners", "distance_covered": "distance_covered",
    "walking_distance": "walking_distance", "running_distance": "running_distance", "sprinting_distance": "sprinting_distance",
    "number_of_sprints": "number_of_sprints", "top_speed": "top_speed",
}
PCT_TOTALS = [("accurate_passes", "accurate_passes_percent", "passes_total"),
              ("accurate_long_balls", "accurate_long_balls_percent", "long_balls_total"),
              ("accurate_crosses", "accurate_crosses_percent", "crosses_total"),
              ("ground_duels_won", "ground_duels_won_percent", "ground_duels_total"),
              ("aerial_duels_won", "aerial_duels_won_percent", "aerial_duels_total"),
              ("successful_dribbles", "successful_dribbles_percent", "dribbles_attempted")]
TEAM_COLS = {
    "possession": "possession_pct", "expected_goals_xg": "xg", "total_shots": "total_shots", "shots_on_target": "shots_on_target",
    "big_chances": "big_chances", "big_chances_missed": "big_chances_missed", "accurate_passes": "passes_accurate",
    "passes": "passes_total", "fouls_committed": "fouls", "corners": "corners", "xg_open_play": "xg_open_play",
    "xg_set_play": "xg_set_play", "non_penalty_xg": "npxg", "xg_on_target_xgot": "xgot", "shots_off_target": "shots_off_target",
    "blocked_shots": "shots_blocked", "hit_woodwork": "hit_woodwork", "shots_inside_box": "shots_inside_box",
    "shots_outside_box": "shots_outside_box", "own_half": "passes_own_half", "opposition_half": "passes_opp_half",
    "accurate_long_balls": "long_balls_accurate", "accurate_crosses": "crosses_accurate", "throws": "throw_ins",
    "touches_in_opposition_box": "touches_opp_box", "offsides": "offsides", "yellow_cards": "yellow_cards",
    "red_cards": "red_cards", "tackles_won": "tackles_won", "interceptions": "interceptions", "blocks": "blocks",
    "clearances": "clearances", "keeper_saves": "keeper_saves", "duels_won": "duels_won", "ground_duels_won": "ground_duels_won",
    "aerial_duels_won": "aerial_duels_won", "successful_dribbles": "dribbles_succeeded",
    "distance_covered": "distance_covered", "walking_distance": "walking_distance", "running_distance": "running_distance",
    "sprinting_distance": "sprinting_distance", "number_of_sprints": "number_of_sprints", "top_speed": "top_speed",
}
TEAM_PCT = [("accurate_long_balls", "accurate_long_balls_pct", "long_balls_total"),
            ("accurate_crosses", "accurate_crosses_pct", "crosses_total"),
            ("ground_duels_won", "ground_duels_won_pct", "ground_duels_total"),
            ("aerial_duels_won", "aerial_duels_won_pct", "aerial_duels_total"),
            ("successful_dribbles", "successful_dribbles_pct", "dribbles_attempted")]
SHOT_OUT = {"goal": "goal", "save": "saved", "miss": "missed", "block": "blocked", "blocked-off-line": "blocked", "post": "woodwork"}
SHOT_SIT = {"regular": "open_play", "assisted": "open_play", "fast-break": "fast_break", "corner": "corner", "set-piece": "set_piece",
            "free-kick": "free_kick", "penalty": "penalty", "throw-in-set-piece": "throw_in"}
SHOT_BODY = {"right-foot": "right_foot", "left-foot": "left_foot", "head": "header", "other": "other"}
POS_LETTER = {"G": "GK", "D": "DF", "M": "MF", "F": "FW"}
POSMAP = {1: "GK", 2: "DF", 3: "MF", 4: "FW"}
UCL_STAGE = {"LEAGUE_STAGE": "League phase", "GROUP_STAGE": "Group stage", "PLAYOFFS": "Knockout play-offs", "PLAYOFF_ROUND": "Knockout play-offs",
             "LAST_16": "Round of 16", "ROUND_OF_16": "Round of 16", "QUARTER_FINALS": "Quarter-finals", "SEMI_FINALS": "Semi-finals", "FINAL": "Final"}
OF_STAGE = {"Group": "Group stage", "League": "League phase", "Playoffs": "Knockout play-offs", "Round of 16": "Round of 16",
            "Quarterfinals": "Quarter-finals", "Semifinals": "Semi-finals", "Final": "Final"}
NICE = {  # display names for clubs new to the database
    "Real Racing Club de Santander": "Racing Santander", "RC Deportivo La Coruña": "Deportivo La Coruña", "Málaga CF": "Málaga",
    "Real Racing Club": "Racing Santander", "RC Deportivo de A Coruña": "Deportivo La Coruña", "Fenerbahçe SK": "Fenerbahçe",
    "AEK Athens FC": "AEK Athens", "Sabah FK": "Sabah", "Viking FK": "Viking",
    "Coventry City FC": "Coventry City", "Hull City AFC": "Hull City", "Paris Saint-Germain FC": "Paris Saint-Germain",
    "FC Bayern München": "Bayern München", "Sport Lisboa e Benfica": "Benfica", "Sporting Clube de Portugal": "Sporting CP",
}
STOP = {"fc", "cf", "ac", "acf", "ssc", "ss", "us", "ud", "cd", "rcd", "rc", "ca", "sd", "sc", "bc", "cfc", "calcio", "club",
        "de", "del", "futbol", "balompie", "afc", "as", "fk", "sk", "kv", "nk", "gnk", "bsc", "pfc", "osc", "the",
        "1907", "1909", "1913", "1919", "1906", "1899", "1846"}
TEAM_ALIAS = {  # source spellings -> names already used in football.db
    "man city": "Manchester City", "man utd": "Manchester United", "man united": "Manchester United", "newcastle": "Newcastle United",
    "nott m forest": "Nottingham Forest", "nottm forest": "Nottingham Forest", "nott ham forest": "Nottingham Forest", "spurs": "Tottenham Hotspur",
    "tottenham": "Tottenham Hotspur", "west ham": "West Ham United", "wolves": "Wolverhampton Wanderers", "brighton": "Brighton & Hove Albion",
    "brighton hove albion": "Brighton & Hove Albion", "leeds": "Leeds United", "leicester": "Leicester City", "ipswich": "Ipswich Town",
    "luton": "Luton Town", "sheffield utd": "Sheffield United", "sheffield united": "Sheffield United", "coventry": "Coventry City",
    "hull": "Hull City", "ath madrid": "Atlético Madrid", "atletico madrid": "Atlético Madrid", "ath bilbao": "Athletic Club",
    "sociedad": "Real Sociedad", "betis": "Real Betis", "vallecano": "Rayo Vallecano", "celta": "Celta Vigo", "espanol": "Espanyol",
    "la coruna": "Deportivo La Coruña", "deportivo la coruna": "Deportivo La Coruña", "santander": "Racing Santander",
    "racing santander": "Racing Santander", "malaga": "Málaga", "inter": "Inter", "internazionale milano": "Inter", "milan": "AC Milan",
    "verona": "Hellas Verona", "oviedo": "Real Oviedo", "valladolid": "Real Valladolid", "paris sg": "Paris Saint-Germain",
    "paris saint germain": "Paris Saint-Germain", "bayern munich": "Bayern München", "bayern munchen": "Bayern München",
    "kobenhavn": "Copenhagen", "slavia prague": "Slavia Praha", "sparta prague": "Sparta Praha", "red bull salzburg": "RB Salzburg",
    "stade brestois 29": "Brest", "olympiakos": "Olympiacos", "olympiakos piraeus": "Olympiacos", "lille": "Lille OSC",
    "espanyol barcelona": "Espanyol", "sporting clube portugal": "Sporting CP", "sport lisboa e benfica": "Benfica", "red star belgrade": "Crvena Zvezda",
    "reial deportiu espanyol barcelona": "Espanyol", "real racing": "Racing Santander", "deportivo a coruna": "Deportivo La Coruña",
}
CLUB_COUNTRY = {  # Champions League clubs new to the database (the fixture lists give no country)
    "Fenerbahçe": "Türkiye", "Galatasaray": "Türkiye", "Beşiktaş": "Türkiye", "AEK Athens": "Greece", "Olympiacos": "Greece",
    "PAOK": "Greece", "Panathinaikos": "Greece", "Sabah": "Azerbaijan", "Qarabağ": "Azerbaijan", "Viking": "Norway",
    "Bodø/Glimt": "Norway", "LASK": "Austria", "Sturm Graz": "Austria", "RB Salzburg": "Austria", "Celtic": "Scotland",
    "Rangers": "Scotland", "Ferencváros": "Hungary", "Dinamo Zagreb": "Croatia", "Crvena Zvezda": "Serbia",
    "Slavia Praha": "Czechia", "Sparta Praha": "Czechia", "Viktoria Plzeň": "Czechia", "Copenhagen": "Denmark",
    "Midtjylland": "Denmark", "Malmö FF": "Sweden", "Shakhtar Donetsk": "Ukraine", "Dynamo Kyiv": "Ukraine",
    "Young Boys": "Switzerland", "Basel": "Switzerland", "Club Brugge": "Belgium", "Union Saint-Gilloise": "Belgium",
    "PSV": "Netherlands", "Feyenoord": "Netherlands", "Ajax": "Netherlands", "Benfica": "Portugal", "Sporting CP": "Portugal",
    "Porto": "Portugal", "Braga": "Portugal", "Kairat": "Kazakhstan", "Pafos": "Cyprus", "Ludogorets": "Bulgaria",
}


# =============================================================================
# Small helpers
# =============================================================================
def fold(s):
    s = "".join(c for c in unicodedata.normalize("NFKD", str(s)) if not unicodedata.combining(c))
    s = s.replace("ø", "o").replace("Ø", "O").replace("ł", "l").replace("ß", "ss").replace("ı", "i")
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).split()


def tkey(name):
    return " ".join(t for t in fold(name) if t not in STOP)


def name_sim(a, b):
    ta, tb = fold(a), fold(b)
    if not ta or not tb:
        return 0
    for x, y in ((ta, tb), (tb, ta)):
        if len(x) >= 2 and all(len(t) == 1 for t in x[:-1]) and len(y) >= 2 and x[-1] == y[-1] and y[0].startswith(x[0]):
            return 0.9
    sa, sb = set(ta), set(tb)
    if ta == tb:
        return 1.0
    jac = len(sa & sb) / len(sa | sb)
    sub = 1.0 if (sa <= sb or sb <= sa) else 0
    last = 1.0 if ta[-1] == tb[-1] else 0
    return 0.35 * jac + 0.25 * sub + 0.2 * last + 0.2 * SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()


def num(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        if v == "":
            return None
        try:
            v = float(v)
        except ValueError:
            return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    f = float(v)
    return int(f) if f.is_integer() else round(f, 4)


def total_from_pct(won, pct):
    won, pct = num(won), num(pct)
    if won is None or pct is None or pct == 0:
        return None
    return int(round(won * 100.0 / pct))


def to_utc(date, hhmm, tz):
    dt = datetime.fromisoformat(f"{date}T{hhmm or '15:00'}").replace(tzinfo=ZoneInfo(tz))
    return dt.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M")


def truthy(v):
    return str(v).strip().lower() in ("true", "1", "yes")


def current_season(today=None):
    today = today or datetime.now(timezone.utc)
    y = today.year if today.month >= 7 else today.year - 1
    return y


# =============================================================================
# Downloads (stdlib only, cached)
# =============================================================================
class Fetcher:
    def __init__(self, cache, max_age_h=6, offline=False):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.max_age = max_age_h * 3600
        self.offline = offline
        self.stats = collections.Counter()

    def _path(self, url):
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("://", 1)[-1])
        return self.cache / safe[-180:]

    def get(self, url, headers=None, binary=False):
        """Return text (or bytes), or None if the resource does not exist."""
        p = self._path(url)
        miss = p.with_suffix(p.suffix + ".404")
        fresh = lambda f: f.exists() and (time.time() - f.stat().st_mtime) < self.max_age
        if fresh(p):
            self.stats["cached"] += 1
            return p.read_bytes() if binary else p.read_text(encoding="utf-8", errors="replace")
        if fresh(miss) or (self.offline and not p.exists()):
            return None
        if self.offline:
            return p.read_bytes() if binary else p.read_text(encoding="utf-8", errors="replace")
        url_q = urllib.parse.quote(url, safe=":/?=&%")
        req = urllib.request.Request(url_q, headers={"User-Agent": f"football-db-updater/{VERSION}", **(headers or {})})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = r.read()
                p.write_bytes(data)
                if miss.exists():
                    miss.unlink()
                self.stats["downloaded"] += 1
                if binary:
                    return data
                for enc in ("utf-8-sig", "latin-1"):
                    try:
                        return data.decode(enc)
                    except UnicodeDecodeError:
                        continue
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    miss.write_text("")
                    self.stats["missing"] += 1
                    return None
                if e.code in (403, 401):
                    log.warning("Access refused (%s) for %s", e.code, url)
                    return None
                if e.code == 429:
                    time.sleep(15 * (attempt + 1))
                    continue
                time.sleep(2 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                log.debug("network error %s on %s", e, url)
                time.sleep(2 * (attempt + 1))
        if p.exists():  # fall back to an older cached copy
            log.warning("Using an older cached copy of %s", url)
            return p.read_bytes() if binary else p.read_text(encoding="utf-8", errors="replace")
        log.warning("Could not download %s", url)
        self.stats["failed"] += 1
        return None

    def download(self, url):
        """Stream a (large) file into the cache and return its path, or None."""
        p = self._path(url)
        if p.exists() and (self.offline or (time.time() - p.stat().st_mtime) < self.max_age):
            self.stats["cached"] += 1
            return p
        if self.offline:
            return None
        tmp = p.with_suffix(p.suffix + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": f"football-db-updater/{VERSION}"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                os.replace(tmp, p)
                self.stats["downloaded"] += 1
                return p
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break
                time.sleep(3 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                log.debug("download error %s on %s", e, url)
                time.sleep(3 * (attempt + 1))
        tmp.unlink(missing_ok=True)
        if p.exists():
            log.warning("Using an older cached copy of %s", url)
            return p
        log.warning("Could not download %s", url)
        self.stats["failed"] += 1
        return None

    def csv(self, url):
        t = self.get(url)
        if not t or not t.strip():
            return None
        try:
            return pd.read_csv(StringIO(t))
        except Exception as e:  # noqa: BLE001
            log.warning("Could not parse CSV %s: %s", url, e)
            return None


# =============================================================================
# Season container
# =============================================================================
class SeasonData:
    """Everything for one competition-season, built in memory before it touches the database."""

    def __init__(self, comp_key, season_name):
        self.comp = comp_key
        self.season = season_name
        self.matches = {}          # key -> dict(match fields)
        self.pms = {}              # (key, pid) -> dict
        self.src = collections.defaultdict(set)
        self.tms = {}              # (key, tid) -> dict
        self.tsrc = collections.defaultdict(set)
        self.sheets = {}           # (key, tid) -> dict
        self.events, self.shots, self.momentum = [], [], []
        self.notes = []
        self.partial = False

    def pm(self, key, pid, tid, src):
        k = (key, pid)
        if k not in self.pms:
            self.pms[k] = dict(team_id=tid, is_starter=None, is_captain=0)
        self.src[k].add(src)
        return self.pms[k]

    def tm(self, key, tid, src):
        self.tms.setdefault((key, tid), {})
        self.tsrc[(key, tid)].add(src)
        return self.tms[(key, tid)]

    def players_of(self, key, tid, played=True):
        return [p for (k, p), d in self.pms.items() if k == key and d["team_id"] == tid
                and (not played or (d.get("minutes_played") or 0) > 0)]

    def finished(self):
        return sum(1 for m in self.matches.values() if m.get("home_score") is not None)


def put(d, col, val, overwrite=True):
    v = num(val)
    if v is None:
        return
    if overwrite or d.get(col) is None:
        d[col] = v


# =============================================================================
# Database registry: teams and players
# =============================================================================
class Registry:
    def __init__(self, con):
        self.con = con
        self.teams = {}       # name -> id
        self.tcountry = {}
        for tid, name, country in con.execute("SELECT team_id, name, country FROM teams"):
            self.teams[name] = tid
            self.tcountry[tid] = country
        self.key2team = {}
        for name, tid in self.teams.items():
            self.key2team.setdefault(tkey(name), tid)
        for alias, name in TEAM_ALIAS.items():
            if name in self.teams:
                self.key2team.setdefault(tkey(alias), self.teams[name])
        self.by_fpl = {c: p for p, c in con.execute("SELECT player_id, fpl_code FROM players WHERE fpl_code IS NOT NULL")}
        self.pname = {p: n for p, n in con.execute("SELECT player_id, name FROM players")}
        self.next_pid = max(self.pname, default=0) + 1
        self.new_players = {}  # pid -> dict
        self.new_teams = []
        self.pos = {}
        self.club_players = collections.defaultdict(set)
        for t, p in con.execute("SELECT DISTINCT team_id, player_id FROM player_match_stats"):
            self.club_players[t].add(p)

    # ---- teams
    def resolve_in(self, name, candidates):
        """Match a source team name to one of a season's team ids (alias / subset / fuzzy)."""
        k = tkey(name)
        a = TEAM_ALIAS.get(k) or TEAM_ALIAS.get(" ".join(fold(name)))
        if a and a in self.teams and self.teams[a] in candidates:
            return self.teams[a]
        names = {tid: next(n for n, i in self.teams.items() if i == tid) for tid in candidates}
        for tid, n in names.items():
            if tkey(n) == k:
                return tid
        ks = set(k.split())
        sub = [tid for tid, n in names.items() if ks and (ks <= set(tkey(n).split()) or set(tkey(n).split()) <= ks)]
        if len(sub) == 1:
            return sub[0]
        best = max(candidates, key=lambda t: SequenceMatcher(None, k, tkey(names[t])).ratio())
        if SequenceMatcher(None, k, tkey(names[best])).ratio() >= 0.6:
            return best
        return None

    def team(self, raw_name, country):
        """Find a club in the database, or add it."""
        name = re.sub(r"\s*\([A-Z]{3}\)$", "", str(raw_name)).strip()
        k = tkey(name)
        a = TEAM_ALIAS.get(k)
        if a and a in self.teams:
            return self.teams[a]
        if k in self.key2team:
            return self.key2team[k]
        nice = NICE.get(name) or re.sub(r"^(FC|AFC|AC|AS|SS|SSC|US|RC|RCD|CD|UD|SD|CA|FK|SK) | (FC|AFC|CF|FK|SK|KV|Calcio)$", "", name).strip()
        if tkey(nice) in self.key2team:
            return self.key2team[tkey(nice)]
        # same club under a longer/shorter name ("RCD Espanyol de Barcelona" = "Espanyol")
        pool = [(t, n) for n, t in self.teams.items() if country is None or self.tcountry.get(t) in (country, None)]
        ks = set(k.split())
        sub = {t for t, n in pool if ks and set(tkey(n).split()) and (ks <= set(tkey(n).split()) or set(tkey(n).split()) <= ks)}
        first = k.split()[0] if k else ""
        if len(sub) > 1:   # "espanyol barcelona" contains both Espanyol and Barcelona: the leading word decides
            sub = {t for t in sub if first in tkey(self.tname(t)).split()}
        if len(sub) == 1:
            t = sub.pop()
            self.key2team[k] = t
            return t
        if pool:
            t, n = max(pool, key=lambda tn: SequenceMatcher(None, k, tkey(tn[1])).ratio())
            if SequenceMatcher(None, k, tkey(n)).ratio() >= 0.85:
                self.key2team[k] = t
                return t
        short = nice if len(nice) <= 14 else nice.split()[0]
        code = re.sub(r"[^A-Z]", "", unicodedata.normalize("NFKD", nice).encode("ascii", "ignore").decode().upper())[:3] or "XXX"
        cur = self.con.execute("INSERT INTO teams (name, short_name, code, country) VALUES (?,?,?,?)", (nice, short, code, country))
        tid = cur.lastrowid
        self.teams[nice] = tid
        self.tcountry[tid] = country
        self.key2team[tkey(nice)] = tid
        self.key2team.setdefault(k, tid)
        self.new_teams.append(nice)
        log.info("  new club added: %s (%s)", nice, country)
        return tid

    def tname(self, tid):
        return next(n for n, i in self.teams.items() if i == tid)

    # ---- players
    def player_fpl(self, code, first, second, web):
        code = int(code)
        if code in self.by_fpl:
            return self.by_fpl[code]
        full = f"{first} {second}".strip()
        name = web if (" " in str(web) and "." not in str(web)) else full
        pid = self.next_pid
        self.next_pid += 1
        self.by_fpl[code] = pid
        self.pname[pid] = name
        self.new_players[pid] = dict(name=name, fpl_code=code)
        return pid

    def player_named(self, name, tid):
        """Player known only by name (e.g. Champions League opponents): reuse a club player if the name matches."""
        cands = sorted(self.club_players.get(tid, ()))
        best, bs = None, 0
        for p in cands:
            s = name_sim(name, self.pname.get(p, ""))
            if s > bs:
                best, bs = p, s
        if best is not None and bs >= 0.6:
            return best
        key = ("named", tid, " ".join(fold(name)))
        for p, d in self.new_players.items():
            if d.get("key") == key:
                return p
        pid = self.next_pid
        self.next_pid += 1
        self.pname[pid] = name
        self.new_players[pid] = dict(name=name, key=key)
        self.club_players[tid].add(pid)
        return pid


def match_names(rows, cands, name_of, pname, threshold=0.5):
    pairs = []
    for i, r in enumerate(rows):
        for pid in cands:
            pairs.append((name_sim(name_of(r), pname.get(pid, "")), i, pid))
    pairs.sort(key=lambda x: -x[0])
    out, used = {}, set()
    for s, i, pid in pairs:
        if s < threshold or i in out or pid in used:
            continue
        out[i] = pid
        used.add(pid)
    return out


# =============================================================================
# Sources
# =============================================================================
def load_openfootball_league(fx, folder, of_code):
    t = fx.get(f"{OF_REPO}/{folder}/{of_code}.json")
    if not t:
        return []
    return json.loads(t).get("matches", [])


def load_football_data(fx, fd_code, div, mirror_lg, csv_dir=None):
    """football-data.co.uk results + basic team stats (direct, then the GitHub mirror)."""
    if csv_dir:
        p = Path(csv_dir) / f"{div}.csv"
        if p.exists():
            return pd.read_csv(p, encoding="latin-1"), "football-data.co.uk (local file)"
    df = fx.csv(FD_URL.format(code=fd_code, div=div))
    if df is not None and len(df):
        return df, "football-data.co.uk"
    df = fx.csv(FD_MIRROR.format(lg=mirror_lg, code=fd_code))
    if df is not None and len(df):
        return df, "football-data.co.uk (GitHub mirror)"
    return None, None


def fd_date(s):
    for f in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(s).strip(), f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def load_fdorg(fx, comp, year, key):
    if not key:
        return None
    t = fx.get(FDORG.format(comp=comp, year=year), headers={"X-Auth-Token": key})
    if not t:
        return None
    try:
        return json.loads(t).get("matches", [])
    except json.JSONDecodeError:
        return None


def fdorg_score(m):
    s = m.get("score") or {}
    dur = s.get("duration", "REGULAR")
    ft, ht = s.get("fullTime") or {}, s.get("halfTime") or {}
    rt, et, pen = s.get("regularTime") or {}, s.get("extraTime") or {}, s.get("penalties") or {}
    if ft.get("home") is None:
        return None
    if dur != "REGULAR" and rt.get("home") is not None:
        hs = rt["home"] + (et.get("home") or 0)
        as_ = rt["away"] + (et.get("away") or 0)
    else:
        hs, as_ = ft["home"], ft["away"]
    went = {"EXTRA_TIME": "ET", "PENALTY_SHOOTOUT": "PEN"}.get(dur)
    return dict(home_score=hs, away_score=as_, ht_home_score=ht.get("home"), ht_away_score=ht.get("away"), went_to=went,
                home_pens=pen.get("home") if went == "PEN" else None, away_pens=pen.get("away") if went == "PEN" else None)


def parse_ucl_txt(txt):
    MON = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
    rows, stage, rnd, year, month, date, hhmm = [], None, None, None, None, None, None
    for line in txt.splitlines():
        if line.startswith("▪"):
            a, _, b = line[1:].strip().partition(", ")
            if a in ("Group", "League", "Playoffs"):
                stage, rnd = OF_STAGE[a], int(re.search(r"(\d+)", b).group(1))
            else:
                stage, rnd = OF_STAGE.get(b, b), None
            continue
        md = re.match(r"^\s{2}(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\w{3}) (\d{1,2})(?: (\d{4}))?\s*$", line)
        if md:
            mo, dd = MON[md.group(1)], int(md.group(2))
            if md.group(3):
                year = int(md.group(3))
            elif month and mo < month:
                year += 1
            month, date = mo, f"{year:04d}-{mo:02d}-{dd:02d}"
            continue
        mm = re.match(r"^\s{4}(?:(\d{1,2}:\d{2})\s+|\s{7})(.+?\([A-Z]{3}\))\s+v\s+(.+?\([A-Z]{3}\))\s*(.*?)\s*$", line)
        if not mm or not date:
            continue
        if mm.group(1):
            hhmm = mm.group(1)
        sc = mm.group(4)
        r = dict(stage=stage, rnd=rnd, date=date, time=hhmm, home=mm.group(2), away=mm.group(3))
        p = re.match(r"(\d+)-(\d+) pen\. (\d+)-(\d+) a\.e\.t\. \((\d+)-(\d+), (\d+)-(\d+)\)", sc)
        e = re.match(r"(\d+)-(\d+) a\.e\.t\. \((\d+)-(\d+), (\d+)-(\d+)\)", sc)
        n = re.match(r"(\d+)-(\d+)(?: \((\d+)-(\d+)\))?$", sc)
        if p:
            r.update(home_score=int(p.group(3)), away_score=int(p.group(4)), ht_home_score=int(p.group(7)), ht_away_score=int(p.group(8)),
                     went_to="PEN", home_pens=int(p.group(1)), away_pens=int(p.group(2)))
        elif e:
            r.update(home_score=int(e.group(1)), away_score=int(e.group(2)), ht_home_score=int(e.group(5)), ht_away_score=int(e.group(6)), went_to="ET")
        elif n:
            r.update(home_score=int(n.group(1)), away_score=int(n.group(2)),
                     ht_home_score=int(n.group(3)) if n.group(3) else None, ht_away_score=int(n.group(4)) if n.group(4) else None)
        rows.append(r)
    return rows


def load_elo_tournament(fx, elo_season, tournament):
    """FPL-Elo-Insights per-gameweek files for one tournament, concatenated."""
    base = f"{ELO_REPO}/{elo_season}/By Tournament/{tournament}"
    out = collections.defaultdict(list)
    gws = []
    for gw in range(1, 39):
        m = fx.csv(f"{base}/GW{gw}/matches.csv")
        if m is None or not len(m):
            continue
        out["matches"].append(m.assign(_gw=gw))
        if "finished" in m and m.finished.map(truthy).any():
            gws.append(gw)
    for gw in gws:
        for f in ("playermatchstats", "shots", "momentum", "lineups", "incidents", "player_match_enrichment",
                  "players", "player_gameweek_stats"):
            if f in ("players", "player_gameweek_stats") and tournament != "Premier League":
                continue
            d = fx.csv(f"{base}/GW{gw}/{f}.csv")
            if d is not None and len(d):
                out[f].append(d.assign(_gw=gw))
    return {k: pd.concat(v, ignore_index=True) for k, v in out.items()}


# =============================================================================
# Builders
# =============================================================================
def mkey(home, away, extra=None):
    return (home, away) if extra is None else (home, away, extra)


def build_league(comp_key, sd, reg, fx, season_year, args):
    """Fixtures + results + basic stats for a domestic league (all three leagues use this)."""
    cfg = COMPS[comp_key]
    folder = f"{season_year}-{str(season_year + 1)[2:]}"
    fd_code = f"{str(season_year)[2:]}{str(season_year + 1)[2:]}"
    of = load_openfootball_league(fx, folder, cfg["of"])
    fd, fd_src = load_football_data(fx, fd_code, cfg["fd"], cfg["fd_mirror"], args.fd_csv_dir)
    org = load_fdorg(fx, cfg["fdorg"], season_year, args.fdorg_key)
    # the season's clubs: from the fullest fixture list available
    names = set()
    for m in of:
        names |= {m["team1"], m["team2"]}
    if not names and fd is not None:
        names = set(fd.HomeTeam) | set(fd.AwayTeam)
    if not names and org:
        names = {m["homeTeam"]["name"] for m in org} | {m["awayTeam"]["name"] for m in org}
    if not names:
        sd.notes.append("no fixture source available")
        return set()
    season_teams = {reg.team(n, cfg["country"]) for n in names}
    if len(season_teams) != 20:
        sd.notes.append(f"expected 20 clubs, found {len(season_teams)}")

    def res(n):
        t = reg.resolve_in(n, season_teams)
        if t is None:
            raise ValueError(f"{cfg['name']}: cannot match club name {n!r}")
        return t

    for m in of:  # full fixture list with matchdays
        h, a = res(m["team1"]), res(m["team2"])
        sc = m.get("score")
        ft = sc.get("ft") if isinstance(sc, dict) else sc
        ht = sc.get("ht") if isinstance(sc, dict) else None
        sd.matches[(h, a)] = dict(home=h, away=a, round_no=int(re.search(r"(\d+)\s*$", m["round"]).group(1)) if m.get("round") else None,
                                  kickoff_utc=to_utc(m["date"], m.get("time"), cfg["tz"]),
                                  home_score=ft[0] if ft else None, away_score=ft[1] if ft else None,
                                  ht_home_score=ht[0] if ht else None, ht_away_score=ht[1] if ht else None, source={"openfootball"})
    if org:
        for m in org:
            h, a = res(m["homeTeam"]["name"]), res(m["awayTeam"]["name"])
            x = sd.matches.setdefault((h, a), dict(home=h, away=a, source=set()))
            x.setdefault("round_no", m.get("matchday"))
            if m.get("utcDate"):
                x["kickoff_utc"] = m["utcDate"][:16].replace("T", " ")
            s = fdorg_score(m) if m.get("status") == "FINISHED" else None
            if s:
                x.update(s)
                x["source"].add("football-data.org")
    if fd is not None:
        for r in fd.to_dict("records"):
            if not isinstance(r.get("HomeTeam"), str):
                continue
            h, a = res(r["HomeTeam"]), res(r["AwayTeam"])
            x = sd.matches.setdefault((h, a), dict(home=h, away=a, round_no=None, source=set()))
            if num(r.get("FTHG")) is not None:
                x.update(home_score=int(r["FTHG"]), away_score=int(r["FTAG"]))
                if num(r.get("HTHG")) is not None:
                    x.update(ht_home_score=int(r["HTHG"]), ht_away_score=int(r["HTAG"]))
                d = fd_date(r.get("Date"))
                if d and (not x.get("kickoff_utc") or x["kickoff_utc"][:10] != d):
                    x["kickoff_utc"] = to_utc(d, str(r.get("Time")) if isinstance(r.get("Time"), str) else None, "Europe/London")
                if isinstance(r.get("Referee"), str) and r["Referee"].strip():
                    x["referee"] = r["Referee"].strip()
                x["source"].add(fd_src)
                for tid, pre in ((h, "H"), (a, "A")):
                    t = sd.tm((h, a), tid, fd_src)
                    for c, col in (("S", "total_shots"), ("ST", "shots_on_target"), ("F", "fouls"), ("C", "corners"),
                                   ("Y", "yellow_cards"), ("R", "red_cards")):
                        put(t, col, r.get(pre + c), overwrite=False)
    sd.notes.append(f"results from: {', '.join(sorted({s for m in sd.matches.values() for s in m['source']}))}")
    return season_teams


POSWORD = {"Goalkeeper": "GK", "Defender": "DF", "Midfielder": "MF", "Forward": "FW"}


def fpl_register(fx, reg, season_year, code_team, E):
    """FPL element id -> player (FPL code, name, position) from the vaastav snapshot and FPL-Elo player lists."""
    fpl_season = f"{season_year}-{str(season_year + 1)[2:]}"
    elo_season = f"{season_year}-{season_year + 1}"
    info, gw_team = {}, {}
    raw = fx.csv(f"{FPL_REPO}/{fpl_season}/players_raw.csv")
    if raw is not None:
        for r in raw.itertuples():
            info[int(r.id)] = dict(code=r.code, first=r.first_name, second=r.second_name, web=r.web_name,
                                   pos=POSMAP.get(int(r.element_type)), team=code_team.get(int(r.team_code)),
                                   dob=getattr(r, "birth_date", None))
    for src in (fx.csv(f"{ELO_REPO}/{elo_season}/players.csv"), E.get("players")):
        if src is None:
            continue
        for r in src.to_dict("records"):
            e = int(r["player_id"])
            info.setdefault(e, dict(code=r["player_code"], first=r["first_name"], second=r["second_name"], web=r["web_name"],
                                    pos=POSWORD.get(r["position"]), team=code_team.get(int(r["team_code"]))))
            if "_gw" in r and num(r.get("team_code")) is not None:
                gw_team[(int(r["_gw"]), e)] = code_team.get(int(r["team_code"]))

    def pid_el(e):
        e = num(e)
        r = info.get(int(e)) if e is not None else None
        if r is None:
            return None
        pid = reg.player_fpl(r["code"], r["first"], r["second"], r["web"])
        if r.get("pos"):
            reg.pos[pid] = r["pos"]
        if pid in reg.new_players:
            reg.new_players[pid].setdefault("pos", r.get("pos"))
            if isinstance(r.get("dob"), str):
                reg.new_players[pid]["dob"] = r["dob"]
        return pid
    return info, gw_team, pid_el


def build_pl_detail(sd, reg, fx, season_year, season_teams):
    """Premier League: official FPL minutes/goals/cards + FotMob match and player stats, shots, momentum."""
    fpl_season = f"{season_year}-{str(season_year + 1)[2:]}"
    elo_season = f"{season_year}-{season_year + 1}"
    teams = fx.csv(f"{FPL_REPO}/{fpl_season}/teams.csv")
    etms = fx.csv(f"{ELO_REPO}/{elo_season}/teams.csv")
    if teams is None and etms is None:
        sd.notes.append("FPL / FotMob data not published for this season yet")
        return
    code_team, id_team = {}, {}
    for t in (teams, etms):
        if t is None:
            continue
        for r in t.itertuples():
            tid = reg.resolve_in(r.name, season_teams)
            if tid is None:
                raise ValueError(f"FPL club name not matched: {r.name!r}")
            code_team[int(r.code)] = tid
            if t is teams:
                id_team[int(r.id)] = tid
    E = load_elo_tournament(fx, elo_season, "Premier League")

    info, gw_team, pid_el = fpl_register(fx, reg, season_year, code_team, E)
    pid_pos = reg.pos          # filled by pid_el: player -> GK / DF / MF / FW (FPL position this season)
    pos_of = pid_pos.get

    # ---- fixtures and results: FotMob (fresher) first, then official FPL fixtures on top
    slug, gw_match = {}, collections.defaultdict(list)
    if "matches" in E:
        for r in E["matches"].drop_duplicates("match_id").to_dict("records"):
            h, a = code_team.get(int(num(r["home_team"]) or -1)), code_team.get(int(num(r["away_team"]) or -1))
            if h is None or a is None or (h, a) not in sd.matches:
                continue
            key, x = (h, a), sd.matches[(h, a)]
            gw_match[(int(r["_gw"]), h)].append(key)
            gw_match[(int(r["_gw"]), a)].append(key)
            if isinstance(r.get("kickoff_time"), str):
                x["kickoff_utc"] = r["kickoff_time"][:16].replace("T", " ")
            if x.get("round_no") is None and num(r.get("gameweek")) is not None:
                x["round_no"] = int(num(r["gameweek"]))
            if not truthy(r.get("finished")) or num(r.get("home_score")) is None:
                continue
            x.update(home_score=int(num(r["home_score"])), away_score=int(num(r["away_score"])))
            x["source"].add("fotmob")
            slug[r["match_id"]] = key
            m = re.search(r"#(\d+)$", str(r.get("match_url") or ""))
            if m:
                x["fotmob_match_id"] = int(m.group(1))
            for side, pre in ((h, "home_"), (a, "away_")):
                t = sd.tm(key, side, "fotmob")
                for c, col in TEAM_COLS.items():
                    put(t, col, r.get(pre + c))
                for won, pct, col in TEAM_PCT:
                    v = total_from_pct(r.get(pre + won), r.get(pre + pct))
                    if v is not None:
                        t[col] = v
    fixtures = fx.csv(f"{FPL_REPO}/{fpl_season}/fixtures.csv")
    fix2key = {}
    if fixtures is not None and id_team:
        for r in fixtures.itertuples():
            key = (id_team[int(r.team_h)], id_team[int(r.team_a)])
            x = sd.matches.setdefault(key, dict(home=key[0], away=key[1], round_no=None, source=set()))
            fix2key[int(r.id)] = key
            if isinstance(r.kickoff_time, str):
                x["kickoff_utc"] = r.kickoff_time[:16].replace("T", " ")
            if x.get("round_no") is None and num(r.event) is not None:
                x["round_no"] = int(r.event)
            if truthy(r.finished) and num(r.team_h_score) is not None:
                x.update(home_score=int(r.team_h_score), away_score=int(r.team_a_score))
                x["source"].add("fpl")

    # ---- official FPL numbers per player per match
    fpl_row, gw_done = {}, set()
    gw = fx.csv(f"{FPL_REPO}/{fpl_season}/gws/merged_gw.csv")
    if gw is not None and fix2key:
        for r in gw.to_dict("records"):
            key, pid = fix2key.get(int(r["fixture"])), pid_el(r["element"])
            if key is None or pid is None:
                continue
            gw_done.add(int(r.get("GW", r.get("round"))))
            fpl_row[(key, pid)] = dict(r, tid=key[0] if truthy(r["was_home"]) else key[1])
    if "player_gameweek_stats" in E:   # newer gameweeks (same numbers, published per gameweek)
        for r in E["player_gameweek_stats"].to_dict("records"):
            g, e = int(r["_gw"]), int(r["id"])
            if g in gw_done or not (num(r.get("minutes")) or 0):
                continue
            tid = gw_team.get((g, e)) or (info.get(e) or {}).get("team")
            keys = gw_match.get((g, tid), [])
            pid = pid_el(e)
            if len(keys) == 1 and pid:            # skipped in double gameweeks (numbers are per gameweek)
                fpl_row[(keys[0], pid)] = dict(r, tid=tid)

    def apply_fpl(key, pid, create=False):
        r = fpl_row.get((key, pid))
        if r is None or ((key, pid) not in sd.pms and not (create and (num(r["minutes"]) or 0) > 0)):
            return
        d = sd.pm(key, pid, r["tid"], "fpl")
        put(d, "minutes_played", r["minutes"])
        put(d, "is_starter", int(num(r.get("starts")) or 0))
        put(d, "goals", r["goals_scored"])
        put(d, "assists", r["assists"], overwrite=False)
        put(d, "own_goals", r["own_goals"])
        put(d, "penalties_missed", r["penalties_missed"], overwrite=False)
        put(d, "yellow_cards", r["yellow_cards"])
        put(d, "red_cards", r["red_cards"])
        put(d, "xg", r.get("expected_goals"), overwrite=False)
        put(d, "xa", r.get("expected_assists"), overwrite=False)
        put(d, "defensive_contributions", r.get("defensive_contribution"))
        if pos_of(pid) == "GK":
            put(d, "saves", r["saves"], overwrite=False)
            put(d, "goals_conceded", r["goals_conceded"], overwrite=False)

    if not slug:
        sd.notes.append("FotMob match data not available yet: FPL numbers only")
        for (key, pid), r in fpl_row.items():
            apply_fpl(key, pid, create=True)
        return

    # ---- FotMob player stats
    lineup_side = {}
    if "lineups" in E:
        for r in E["lineups"].to_dict("records"):
            key, pid = slug.get(r["match_id"]), pid_el(r["player_id"])
            if key and pid:
                lineup_side[(key, pid)] = key[0] if r["team_side"] == "home" else key[1]
    if "playermatchstats" in E:
        p = E["playermatchstats"]
        p = p[p.match_id.isin(slug)]
        match_end = p[p.minutes_played > 0].groupby("match_id").finish_min.max().to_dict()
        key_gw = {k: g for (g, _), ks in gw_match.items() for k in ks}
        for r in p.to_dict("records"):
            key, pid = slug[r["match_id"]], pid_el(r["player_id"])
            if pid is None:
                continue
            g = key_gw.get(key)
            side = lineup_side.get((key, pid)) or (fpl_row.get((key, pid)) or {}).get("tid") or gw_team.get((g, int(r["player_id"])))
            if side not in key:
                side = (info.get(int(r["player_id"])) or {}).get("team")
            if side not in key:
                continue
            d = sd.pm(key, pid, side, "fotmob")
            for c, col in PMS_COLS.items():
                if c in r:
                    put(d, col, r[c])
            for won, pct, col in PCT_TOTALS:
                v = total_from_pct(r.get(won), r.get(pct))
                if v is not None:
                    d[col] = v
            apply_fpl(key, pid)
            st, fi, mins = num(r.get("start_min")), num(r.get("finish_min")), num(r.get("minutes_played")) or 0
            if (key, pid) not in fpl_row:
                d["is_starter"] = int(mins > 0 and not (st and st > 0))
            if mins > 0:
                if st and st > 0:
                    d["sub_on_minute"] = st
                end = match_end.get(r["match_id"])
                if fi is not None and end is not None and st is not None and st < fi < end and not (d.get("red_cards") or 0):
                    d["sub_off_minute"] = fi
    for key, pid in list(fpl_row):   # appearances FotMob does not list
        apply_fpl(key, pid, create=True)

    # ---- line-ups / detailed feed, when the dataset publishes them for this season
    if "lineups" in E:
        for r in E["lineups"].to_dict("records"):
            key, pid = slug.get(r["match_id"]), pid_el(r["player_id"])
            if not key or not pid:
                continue
            d = sd.pm(key, pid, lineup_side[(key, pid)], "lineups")
            d["is_starter"] = int(truthy(r["is_starting"]))
            put(d, "shirt_number", r.get("jersey_number"))
            d["position"] = POS_LETTER.get(r.get("position"))
            d.setdefault("minutes_played", 0)
            if isinstance(r.get("formation"), str):
                sd.sheets[(key, lineup_side[(key, pid)])] = dict(formation=r["formation"], source="lineups feed")
    if "player_match_enrichment" in E:
        for r in E["player_match_enrichment"].to_dict("records"):
            d = sd.pms.get((slug.get(r["match_id"]), pid_el(r["player_id"])))
            if d is None:
                continue
            put(d, "rating", r.get("rating"))
            put(d, "possession_lost", r.get("possession_lost"))
            put(d, "punches", r.get("goalkeeper_punches"))
            put(d, "passes_total", r.get("total_passes"))
            put(d, "long_balls_total", r.get("total_long_balls"))
            put(d, "crosses_total", r.get("total_crosses"))
            put(d, "dribbles_attempted", r.get("total_dribbles"))

    # ---- shots. FotMob lists own goals as a 'goal' by the defender, credited to the other side.
    shots_by = collections.defaultdict(list)
    if "shots" in E:
        for r in E["shots"][E["shots"].match_id.isin(slug)].to_dict("records"):
            key = slug[r["match_id"]]
            tid = key[0] if truthy(r["is_home"]) else key[1]
            pid = pid_el(r["player_id"])
            own = r["outcome"] == "ownGoal" or (r["outcome"] == "goal" and pid is not None and (key, pid) in sd.pms
                                                and sd.pms[(key, pid)]["team_id"] != tid)
            mi, add = num(r["minute"]), num(r["added_time"])
            shots_by[key].append(dict(mi=mi or 0, add=add or 0, tid=tid, pid=pid, goal=r["outcome"] in ("goal", "ownGoal"),
                                      own=own, sit=r["situation"], xg=num(r["xg"]) or 0))
            if own:
                continue
            sd.shots.append(dict(key=key, team_id=tid, player_id=pid, minute=mi, added_time=add,
                                 period="1H" if (mi or 0) <= 45 else "2H",
                                 x=round(105 - num(r["start_x"]) * 1.05, 1) if num(r["start_x"]) is not None else None,
                                 y=round(num(r["start_y"]) * 0.68, 1) if num(r["start_y"]) is not None else None,
                                 xg=num(r["xg"]), xgot=num(r["xgot"]), outcome=SHOT_OUT.get(r["outcome"], "missed"),
                                 body_part=SHOT_BODY.get(r["body_part"]), situation=SHOT_SIT.get(r["situation"]), is_own_goal=0,
                                 goal_mouth_y=num(r["goal_mouth_y"]), goal_mouth_z=num(r["goal_mouth_z"]), source="fotmob shots"))
    if "incidents" in E:
        add_incidents(sd, E["incidents"], slug, pid_el)
    else:
        ok = 0
        for key, sh in shots_by.items():
            m = sd.matches[key]
            goals = sorted((s for s in sh if s["goal"]), key=lambda s: (s["mi"], s["add"]))
            hs = sum(1 for g in goals if g["tid"] == key[0])
            if (hs, len(goals) - hs) != (m.get("home_score"), m.get("away_score")):
                continue   # incomplete shot data: leave this match without a goal timeline
            fill_unknown_scorers(sd, key, goals)
            h = a = 0
            for g in goals:
                h, a = (h + 1, a) if g["tid"] == key[0] else (h, a + 1)
                sd.events.append(dict(key=key, team_id=g["tid"], minute=g["mi"], added_time=g["add"] or None,
                                      event_type="own_goal" if g["own"] else "penalty_goal" if g["sit"] == "penalty" else "goal",
                                      player_id=g["pid"], home_score_after=h, away_score_after=a, source="fotmob shots"))
            ok += 1
        sd.notes.append(f"goal timelines (from shots) matching the score: {ok} of {len(slug)} matches")
        add_subs_from_minutes(sd, pid_pos)
    for (key, pid), d in sd.pms.items():
        if (d.get("minutes_played") or 0) > 0 and key in shots_by:
            d["npxg"] = round(sum(s["xg"] for s in shots_by[key] if s["pid"] == pid and not s["own"] and s["sit"] != "penalty"), 3)
    if "momentum" in E:
        for r in E["momentum"][E["momentum"].match_id.isin(slug)].to_dict("records"):
            sd.momentum.append((slug[r["match_id"]], num(r["minute"]), num(r["value"])))
    sd.notes.append(f"FotMob stats for {len(slug)} matches; FPL numbers for {len({k for k, _ in fpl_row})} matches")


def fill_unknown_scorers(sd, key, goals):
    """Some FotMob shots have no player. Name the scorer when the official goal tallies leave exactly one candidate."""
    unknown = [g for g in goals if g["pid"] is None]
    if not unknown:
        return
    rows = {p: d for (k, p), d in sd.pms.items() if k == key and (d.get("minutes_played") or 0) > 0}
    left = {p: (d.get("goals") or 0) - sum(1 for g in goals if g["pid"] == p and not g["own"]) for p, d in rows.items()}
    pens = {p: (d.get("penalty_goals") or 0) - sum(1 for g in goals if g["pid"] == p and g["sit"] == "penalty") for p, d in rows.items()}
    ogs = {p: (d.get("own_goals") or 0) - sum(1 for g in goals if g["pid"] == p and g["own"]) for p, d in rows.items()}
    for g in unknown:
        cands = [p for p, d in rows.items() if d["team_id"] == g["tid"] and left[p] > 0 and (g["sit"] != "penalty" or pens[p] > 0)]
        own = [p for p, d in rows.items() if d["team_id"] != g["tid"] and ogs[p] > 0]
        if len(cands) == 1 and not own:
            p = cands[0]
            left[p] -= 1
            pens[p] -= g["sit"] == "penalty"
        elif not cands and len(own) == 1:
            p = own[0]
            ogs[p] -= 1
            g["own"] = True
        else:
            continue
        g["pid"] = p
        for s in sd.shots:   # the same shot in the shot map
            if s["key"] == key and s["player_id"] is None and s["outcome"] == "goal" and (s["minute"] or 0) == g["mi"] \
                    and (s["added_time"] or 0) == g["add"]:
                if g["own"]:
                    sd.shots.remove(s)
                else:
                    s["player_id"] = p
                break


def add_subs_from_minutes(sd, pid_pos):
    for key in {k for (k, _) in sd.pms}:
        for tid in key[:2]:
            rows = [(p, d) for (k, p), d in sd.pms.items() if k == key and d["team_id"] == tid]
            ons, offs = collections.defaultdict(list), collections.defaultdict(list)
            for p, d in rows:
                if d.get("sub_on_minute") and (d.get("minutes_played") or 0) > 0:
                    ons[d["sub_on_minute"]].append(p)
                if d.get("sub_off_minute"):
                    offs[d["sub_off_minute"]].append(p)
            for minute, on_list in ons.items():
                off_list, todo, pair = list(offs.get(minute, [])), list(on_list), {}
                changed = True
                while changed and todo:
                    changed = False
                    for p in list(todo):
                        same = [q for q in off_list if pid_pos.get(q) == pid_pos.get(p)]
                        if len(same) == 1:
                            pair[p] = same[0]; off_list.remove(same[0]); todo.remove(p); changed = True
                    if len(todo) == 1 and len(off_list) == 1:
                        pair[todo[0]] = off_list.pop(); todo.clear()
                for p in on_list:
                    mi, add = (90, minute - 90) if minute > 90 else (minute, None)
                    sd.events.append(dict(key=key, team_id=tid, minute=mi, added_time=add, event_type="substitution",
                                          player_id=p, related_player_id=pair.get(p), source="fotmob (start/finish minutes)"))


def add_incidents(sd, inc, slug, pid_of, side_map=None, name_pid=None):
    """Goals, cards, substitutions and VAR from the detailed incident feed."""
    inc = inc[inc.match_id.isin(slug)]
    ok = 0
    for s, g in inc.groupby("match_id"):
        key = slug[s]
        sides = side_map[s] if side_map else {"home": key[0], "away": key[1]}
        flip = sides["home"] != key[0]
        g = g.sort_values(["minute", "added_time", "incident_index"], na_position="first", ascending=[True, True, False])
        h = a = 0
        goals, other = [], []
        def who(pid_raw, name, side):
            if num(pid_raw) is not None:
                p = pid_of(pid_raw)
                if p:
                    return p
            if name_pid and isinstance(name, str):
                return name_pid(key, side, name)
            return None
        for r in g.to_dict("records"):
            t, mi, add = r["incident_type"], num(r["minute"]), num(r["added_time"])
            if mi is None or mi < 0:
                continue
            side = sides.get(r["team_side"]) if r["team_side"] in ("home", "away") else None
            p = who(r.get("player_id"), r.get("player_name"), side)
            if t == "goal":
                if mi > 120:
                    continue
                hs, as_ = num(r["home_score"]), num(r["away_score"])
                scoring = sides["home"] if hs is not None and hs > h else sides["away"]
                if hs is not None:
                    h, a = hs, as_
                ast = who(r.get("assist_player_id"), r.get("assist_player_name"), side)
                goals.append(dict(key=key, team_id=scoring, minute=mi, added_time=add,
                                  event_type={"penalty": "penalty_goal", "ownGoal": "own_goal"}.get(r.get("goal_type"), "goal"),
                                  player_id=p, related_player_id=ast, home_score_after=a if flip else h,
                                  away_score_after=h if flip else a, source="detailed feed"))
            elif t == "card" and p:
                other.append(dict(key=key, team_id=side, minute=mi, added_time=add, player_id=p, source="detailed feed",
                                  event_type={"yellow": "yellow_card", "red": "red_card", "yellowRed": "second_yellow"}.get(r.get("card_type"), "yellow_card")))
            elif t == "substitution" and side:
                q = who(r.get("secondary_player_id"), r.get("secondary_player_name"), side)
                sp, sq = sd.pms.get((key, p), {}).get("is_starter"), sd.pms.get((key, q), {}).get("is_starter")
                on, off = (q, p) if (sp == 1 and sq != 1) or (sp is None and sq == 0) else (p, q)
                other.append(dict(key=key, team_id=side, minute=mi, added_time=add, event_type="substitution", player_id=on,
                                  related_player_id=off, source="detailed feed"))
                if on and (key, on) in sd.pms:
                    sd.pms[(key, on)]["sub_on_minute"] = mi
                if off and (key, off) in sd.pms:
                    sd.pms[(key, off)]["sub_off_minute"] = mi
            elif t == "varDecision":
                other.append(dict(key=key, team_id=side, minute=mi, added_time=add, event_type="var", player_id=p,
                                  detail=r.get("text") if isinstance(r.get("text"), str) else None, source="detailed feed"))
        m = sd.matches[key]
        final = (a, h) if flip else (h, a)
        sd.events.extend(other)
        if final == (m.get("home_score"), m.get("away_score")) and len(goals) == h + a:
            sd.events.extend(goals)
            ok += 1
    sd.notes.append(f"incident timelines matching the score: {ok}")


def load_opta(fx, comp_key, season_year):
    """Opta player stats, line-ups and fixtures for one competition-season (pannadata release). None if unavailable."""
    code = OPTA_COMP.get(comp_key)
    if not code:
        return None
    try:
        import pyarrow.dataset as pads
    except ImportError:
        log.warning("  Opta data skipped: install pyarrow (pip install pyarrow) to add line-ups and the stats FotMob leaves out")
        return None
    season = f"{season_year}-{season_year + 1}"
    out = {}
    for name in ("opta_fixtures", "opta_lineups", "opta_player_stats"):
        p = fx.download(f"{OPTA_REL}/{name}.parquet")
        if p is None:
            return None
        try:
            flt = (pads.field("competition") == code) & (pads.field("season") == season)
            out[name] = pads.dataset(str(p)).to_table(filter=flt).to_pandas()
        except Exception as e:  # noqa: BLE001
            log.warning("  Opta file %s unreadable (%s)", name, e)
            return None
    if not len(out["opta_player_stats"]):
        return None
    return out


def apply_opta(sd, reg, opta, season_teams):
    """Line-ups (shirt number, position, captain, substitution minutes), half-time scores and every player stat FotMob
    left empty, from Opta. Opta players are matched to the database players of the same match and team by name and minutes."""
    fxt, lu, ps = opta["opta_fixtures"], opta["opta_lineups"], opta["opta_player_stats"]
    names = {}
    for n, t in zip(pd.concat([fxt.home_team, fxt.away_team]), pd.concat([fxt.home_team_id, fxt.away_team_id])):
        names[t] = n
    tmap = {t: reg.resolve_in(n, season_teams) for t, n in names.items()}
    key_of = {}
    ht = 0
    for r in fxt.itertuples():
        h, a = tmap.get(r.home_team_id), tmap.get(r.away_team_id)
        m = sd.matches.get((h, a))
        if m is None:
            continue
        key_of[r.match_id] = (h, a)
        if m.get("home_score") is not None and (num(r.home_score), num(r.away_score)) == (m["home_score"], m["away_score"]) \
                and m.get("ht_home_score") is None and num(r.home_score_ht) is not None:
            m.update(ht_home_score=int(r.home_score_ht), ht_away_score=int(r.away_score_ht))
            m["source"].add("opta")
            ht += 1
    nform = 0
    if "team_formation" in ps.columns:   # formation of each team (FotMob uses Opta's formation names)
        for (mid, otid), f in ps.dropna(subset=["team_formation"]).groupby(["match_id", "team_id"]).team_formation.first().items():
            key, tid = key_of.get(mid), tmap.get(otid)
            f = re.sub(r"\D", "", str(f))
            if key and tid in key and f and (key, tid) not in sd.sheets:
                sd.sheets[(key, tid)] = dict(formation="-".join(f), source="opta (pannadata)")
                nform += 1
    num_cols = [c for c in ps.columns if ps[c].dtype.kind in "fi"]
    ps = ps.copy()
    ps[num_cols] = ps[num_cols].fillna(0)
    stats = {(r["match_id"], r["player_id"]): r for r in ps.to_dict("records")}
    agree, filled, matched, lineups_done = collections.Counter(), collections.Counter(), 0, set()
    for (mid, otid), g in lu.groupby(["match_id", "team_id"]):
        key = key_of.get(mid)
        tid = tmap.get(otid)
        if key is None or tid not in key:
            continue
        cands = [p for (k, p), d in sd.pms.items() if k == key and d["team_id"] == tid]
        if not cands:
            continue
        rows = g.to_dict("records")
        pairs = []
        for i, r in enumerate(rows):
            full = r.get("known_name") if isinstance(r.get("known_name"), str) and r["known_name"].strip() else r["player_name"]
            for p in cands:
                s_ = max(name_sim(full, reg.pname.get(p, "")), name_sim(r["player_name"], reg.pname.get(p, "")))
                dm = abs((num(r.get("minutes_played")) or 0) - (sd.pms[(key, p)].get("minutes_played") or 0))
                if (s_ >= 0.5 and dm <= 3) or s_ >= 0.85:
                    pairs.append((-(s_ - dm / 100), i, p))
        used_i, used_p = set(), set()
        for _, i, p in sorted(pairs):
            if i in used_i or p in used_p:
                continue
            used_i.add(i)
            used_p.add(p)
            r, d = rows[i], sd.pms[(key, p)]
            matched += 1
            lineups_done.add(key)
            sd.src[(key, p)].add("opta")
            put(d, "shirt_number", r.get("shirt_number"), overwrite=False)
            pos = OPTA_POS.get(r.get("position")) or OPTA_POS.get(r.get("sub_position")) or reg.pos.get(p)
            if d.get("position") is None and pos:
                d["position"] = pos
            if isinstance(r.get("captain"), str) and r["captain"].strip() or r.get("captain") is True:
                d["is_captain"] = 1
            if (d.get("minutes_played") or 0) > 0:
                if d.get("sub_on_minute") is None and not truthy(r.get("is_starter")) and (num(r.get("sub_on_minute")) or 0) > 0:
                    d["sub_on_minute"] = int(num(r["sub_on_minute"]))
                if d.get("sub_off_minute") is None and (num(r.get("sub_off_minute")) or 0) > 0 and not (d.get("red_cards") or 0):
                    d["sub_off_minute"] = int(num(r["sub_off_minute"]))
            o = stats.get((mid, r["player_id"]))
            if o is None or (d.get("minutes_played") or 0) == 0:
                continue
            fills = dict(OPTA_FILL, **(OPTA_GK_FILL if (pos or d.get("position")) == "GK" else {}))
            for col, fn in fills.items():
                v = num(fn(o))
                if v is None:
                    continue
                if d.get(col) is None:
                    d[col] = v
                    filled[col] += 1
                else:
                    agree[col] += int(d[col] == v)
                    agree[col + "#"] += 1
            if d.get("xgot") is None and (d.get("shots_on_target") or 0) == 0:
                d["xgot"] = 0
            for won, tot in (("tackles_won", "tackles_total"), ("dribbles_succeeded", "dribbles_attempted"),
                             ("crosses_accurate", "crosses_total"), ("passes_accurate", "passes_total"), ("long_balls_accurate", "long_balls_total")):
                if d.get(won) is not None and d.get(tot) is not None and d[tot] < d[won]:   # two providers' counts: keep totals >= successes
                    d[tot] = d[won]
    sd.notes.append(f"Opta: {matched} players matched in {len(lineups_done)} matches, {ht} half-time scores, {nform} formations, "
                    f"{sum(filled.values())} empty stat cells filled")
    checks = [c for c in ("touches", "passes_accurate", "tackles_won", "interceptions", "clearances", "aerial_duels_won") if agree[c + "#"]]
    if checks:
        sd.notes.append("Opta agrees exactly with FotMob on " + ", ".join(f"{c} {agree[c] / agree[c + '#'] * 100:.0f}%" for c in checks))


def team_physical_from_players(sd):
    """FotMob gives distance and sprints per player only: team values are the sums (top speed: the fastest player)."""
    n = 0
    for (key, tid), t in sd.tms.items():
        rows = [d for (k, p), d in sd.pms.items() if k == key and d["team_id"] == tid and (d.get("minutes_played") or 0) > 0]
        if not rows or not any(d.get("distance_covered") is not None for d in rows):
            continue
        for col in ("distance_covered", "walking_distance", "running_distance", "sprinting_distance", "number_of_sprints"):
            vals = [d.get(col) for d in rows if d.get(col) is not None]
            if vals and t.get(col) is None:
                t[col] = round(sum(vals), 2)
        speeds = [d["top_speed"] for d in rows if d.get("top_speed") is not None]
        if speeds and t.get("top_speed") is None:
            t["top_speed"] = max(speeds)
        n += 1
    if n:
        sd.notes.append(f"team distance / sprints summed from players for {n} team-matches")


def ht_from_timeline(sd):
    """Half-time score from a complete goal timeline, when no source gave it."""
    n = 0
    goals = collections.defaultdict(list)
    for e in sd.events:
        if e["event_type"] in ("goal", "penalty_goal", "own_goal"):
            goals[e["key"]].append(e)
    for key, m in sd.matches.items():
        if m.get("home_score") is None or m.get("ht_home_score") is not None:
            continue
        g = goals.get(key, [])
        if len(g) != m["home_score"] + m["away_score"]:
            continue
        first = [e for e in g if e["minute"] <= 45]
        m.update(ht_home_score=sum(e["team_id"] == m["home"] for e in first), ht_away_score=sum(e["team_id"] == m["away"] for e in first))
        n += 1
    if n:
        sd.notes.append(f"half-time scores from the goal timeline: {n}")


def build_ucl(sd, reg, fx, season_year, args):
    folder = f"{season_year}-{str(season_year + 1)[2:]}"
    rows = []
    org = load_fdorg(fx, "CL", season_year, args.fdorg_key)
    txt = None if org else fx.get(f"{OF_UCL}/{folder}/cl.txt")
    if org:
        for m in org:
            r = dict(stage=UCL_STAGE.get(m.get("stage"), m.get("stage")), rnd=m.get("matchday") if m.get("stage") in ("LEAGUE_STAGE", "GROUP_STAGE") else None,
                     kickoff_utc=(m.get("utcDate") or "")[:16].replace("T", " "), home=m["homeTeam"]["name"], away=m["awayTeam"]["name"],
                     group=m.get("group"))
            s = fdorg_score(m) if m.get("status") == "FINISHED" else None
            if s:
                r.update(s)
            rows.append(r)
        src = "football-data.org"
    elif txt:
        rows = parse_ucl_txt(txt)
        for r in rows:
            r["kickoff_utc"] = to_utc(r["date"], r["time"], "Europe/Paris")
        src = "openfootball"
    else:
        sd.partial = True
        sd.notes.append("no full Champions League fixture list yet (openfootball has not published this season; a free "
                        "football-data.org key adds it): loading the English clubs' matches only, without a league table")
        build_ucl_english(sd, reg, fx, season_year, create=True)
        return
    seen = collections.Counter()
    country = lambda raw: {"ENG": "England", "ESP": "Spain", "ITA": "Italy"}.get((re.search(r"\(([A-Z]{3})\)$", raw) or [None, None])[1], None)
    for r in rows:
        h = reg.team(r["home"], country(r["home"]) or None)
        a = reg.team(r["away"], country(r["away"]) or None)
        leg = None
        if r["stage"] not in ("League phase", "Group stage", "Final"):
            seen[(r["stage"], frozenset((h, a)))] += 1
            leg = seen[(r["stage"], frozenset((h, a)))]
        key = (h, a, r["stage"], leg)
        sd.matches[key] = dict(home=h, away=a, round_no=r.get("rnd"), stage=r["stage"], leg=leg, kickoff_utc=r["kickoff_utc"],
                               home_score=r.get("home_score"), away_score=r.get("away_score"), ht_home_score=r.get("ht_home_score"),
                               ht_away_score=r.get("ht_away_score"), went_to=r.get("went_to"), home_pens=r.get("home_pens"),
                               away_pens=r.get("away_pens"), source={src}, group=r.get("group"))
    sd.notes.append(f"fixtures from {src}: {len(sd.matches)}")
    build_ucl_english(sd, reg, fx, season_year)


SLUG_UPPER = {"fc", "fk", "sk", "rb", "psv", "aek", "cp", "lask", "ac", "as", "afc", "sc", "bsc", "kv", "osc", "paok", "az"}


def slug_name(s):
    return " ".join(w.upper() if w in SLUG_UPPER else w.capitalize() for w in s.split("-"))


def ucl_stage_from_date(d, season_year):
    """Fallback stage label when there is no official fixture list (only used for the English-clubs-only mode)."""
    if d < f"{season_year + 1}-02-01":
        return "League phase"
    md = d[5:10]
    return ("Knockout play-offs" if md < "03-01" else "Round of 16" if md < "04-01" else "Quarter-finals" if md < "04-22"
            else "Semi-finals" if md < "05-20" else "Final")


def build_ucl_english(sd, reg, fx, season_year, create=False):
    """FotMob stats for English clubs' Champions League matches (FPL-Elo-Insights). The dataset has swapped home and
    away before, so with a fixture list every match is re-oriented against it and kept only if the score agrees.
    create=True builds the matches themselves from this dataset (when no full fixture list exists yet)."""
    elo_season = f"{season_year}-{season_year + 1}"
    E = load_elo_tournament(fx, elo_season, "Champions League")
    etms = fx.csv(f"{ELO_REPO}/{elo_season}/teams.csv")
    if "matches" not in E or etms is None:
        sd.notes.append("no FotMob Champions League data for English clubs yet")
        return
    eng = {int(c): reg.team(n, "England") for c, n in zip(etms.code, etms.name)}
    info, _, pid_el = fpl_register(fx, reg, season_year, eng, E)
    M = E["matches"].drop_duplicates("match_id").to_dict("records")

    def parse(r):
        home_is_eng = num(r.get("home_team")) is not None
        et = eng.get(int(num(r["home_team"] if home_is_eng else r["away_team"]) or -1))
        parts = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", r["match_id"].split("-champions-league-")[-1]).split("-vs-")
        return home_is_eng, et, parts[1] if home_is_eng else parts[0]

    if create:
        lp = sorted({datetime.fromisoformat(r["kickoff_time"][:10]).isocalendar()[:2] for r in M if isinstance(r.get("kickoff_time"), str)
                     and r["kickoff_time"][:10] < f"{season_year + 1}-02-01"})
        seen = collections.Counter()
        for r in sorted(M, key=lambda r: str(r.get("kickoff_time"))):
            home_is_eng, et, opp_slug = parse(r)
            if et is None or not isinstance(r.get("kickoff_time"), str):
                continue
            opp = reg.team(slug_name(opp_slug), None)
            h, a = (et, opp) if home_is_eng else (opp, et)
            d = r["kickoff_time"][:10]
            stage = ucl_stage_from_date(d, season_year)
            rnd = lp.index(datetime.fromisoformat(d).isocalendar()[:2]) + 1 if stage == "League phase" else None
            leg = None
            if stage not in ("League phase", "Final"):
                seen[(stage, frozenset((h, a)))] += 1
                leg = seen[(stage, frozenset((h, a)))]
            fin = truthy(r.get("finished")) and num(r.get("home_score")) is not None
            sd.matches[(h, a, stage, leg)] = dict(home=h, away=a, round_no=rnd, stage=stage, leg=leg,
                                                  kickoff_utc=r["kickoff_time"][:16].replace("T", " "),
                                                  home_score=int(num(r["home_score"])) if fin else None,
                                                  away_score=int(num(r["away_score"])) if fin else None, source={"fotmob"})
    slug, sides = {}, {}
    used = set()
    for r in M:
        if not truthy(r.get("finished")):
            continue
        home_is_eng, et, opp_slug = parse(r)
        if et is None:
            continue
        best, bs = None, -1
        for key, m in sd.matches.items():
            if key in used or et not in (m["home"], m["away"]) or m.get("home_score") is None:
                continue
            opp = m["away"] if m["home"] == et else m["home"]
            sim = name_sim(opp_slug.replace("-", " "), reg.tname(opp))
            near = isinstance(r.get("kickoff_time"), str) and bool(m.get("kickoff_utc")) and abs(
                (datetime.fromisoformat(r["kickoff_time"][:10]) - datetime.fromisoformat(m["kickoff_utc"][:10])).days) <= 3
            if not near and sim < 0.75:
                continue   # neither the date nor the opponent agrees: not this fixture
            s_ = sim + near
            eh = et if home_is_eng else opp
            ours = (m["home_score"], m["away_score"]) if m["home"] == eh else (m["away_score"], m["home_score"])
            if (num(r["home_score"]), num(r["away_score"])) == ours:
                s_ += 0.6
            if s_ > bs:
                best, bs = key, s_
        if best is None:
            continue
        m = sd.matches[best]
        opp = m["away"] if m["home"] == et else m["home"]
        eh, ea = (et, opp) if home_is_eng else (opp, et)
        ours = (m["home_score"], m["away_score"]) if m["home"] == eh else (m["away_score"], m["home_score"])
        if (num(r["home_score"]), num(r["away_score"])) != ours:
            continue
        used.add(best)
        slug[r["match_id"]] = best
        sides[r["match_id"]] = {"home": eh, "away": ea, "eng": et}
        mm = re.search(r"#(\d+)$", str(r.get("match_url") or ""))
        if mm:
            m["fotmob_match_id"] = int(mm.group(1))
        for side, pre in ((eh, "home_"), (ea, "away_")):
            t = sd.tm(best, side, "fotmob")
            for c, col in TEAM_COLS.items():
                put(t, col, r.get(pre + c))
            for won, pct, col in TEAM_PCT:
                v = total_from_pct(r.get(pre + won), r.get(pre + pct))
                if v is not None:
                    t[col] = v
    if "playermatchstats" in E:
        p = E["playermatchstats"]
        p = p[p.match_id.isin(slug)]
        match_end = p[p.minutes_played > 0].groupby("match_id").finish_min.max().to_dict()
        for r in p.to_dict("records"):
            key, pid = slug[r["match_id"]], pid_el(r["player_id"])
            if pid is None:
                continue
            d = sd.pm(key, pid, sides[r["match_id"]]["eng"], "fotmob")
            for c, col in PMS_COLS.items():
                if c in r:
                    put(d, col, r[c])
            for won, pct, col in PCT_TOTALS:
                v = total_from_pct(r.get(won), r.get(pct))
                if v is not None:
                    d[col] = v
            st, fi, mins = num(r.get("start_min")), num(r.get("finish_min")), num(r.get("minutes_played")) or 0
            d["is_starter"] = int(mins > 0 and not (st and st > 0))
            if mins > 0:
                if st and st > 0:
                    d["sub_on_minute"] = st
                end = match_end.get(r["match_id"])
                if fi is not None and end is not None and st is not None and st < fi < end:
                    d["sub_off_minute"] = fi
    if "shots" in E:
        for r in E["shots"][E["shots"].match_id.isin(slug)].to_dict("records"):
            key = slug[r["match_id"]]
            tid = sides[r["match_id"]]["home" if truthy(r["is_home"]) else "away"]
            pid = pid_el(r["player_id"]) if num(r.get("player_id")) is not None else (
                reg.player_named(r["player_name"], tid) if isinstance(r.get("player_name"), str) else None)
            if r["outcome"] == "ownGoal" or (r["outcome"] == "goal" and pid is not None and (key, pid) in sd.pms
                                             and sd.pms[(key, pid)]["team_id"] != tid):
                continue
            mi = num(r["minute"])
            sd.shots.append(dict(key=key, team_id=tid, player_id=pid, minute=mi, added_time=num(r["added_time"]),
                                 period="1H" if (mi or 0) <= 45 else "2H",
                                 x=round(105 - num(r["start_x"]) * 1.05, 1) if num(r["start_x"]) is not None else None,
                                 y=round(num(r["start_y"]) * 0.68, 1) if num(r["start_y"]) is not None else None,
                                 xg=num(r["xg"]), xgot=num(r["xgot"]), outcome=SHOT_OUT.get(r["outcome"], "missed"),
                                 body_part=SHOT_BODY.get(r["body_part"]), situation=SHOT_SIT.get(r["situation"]), is_own_goal=0,
                                 goal_mouth_y=num(r["goal_mouth_y"]), goal_mouth_z=num(r["goal_mouth_z"]), source="fotmob shots"))
    if "momentum" in E:
        for r in E["momentum"][E["momentum"].match_id.isin(slug)].to_dict("records"):
            key = slug[r["match_id"]]
            sgn = -1 if sides[r["match_id"]]["home"] != sd.matches[key]["home"] else 1
            sd.momentum.append((key, num(r["minute"]), sgn * num(r["value"])))
    if "incidents" in E:
        add_incidents(sd, E["incidents"], slug, pid_el, side_map=sides,
                      name_pid=lambda key, side, name: reg.player_named(name, side) if side else None)
    sd.notes.append(f"FotMob stats for English clubs' matches: {len(slug)}")


# =============================================================================
# Standings
# =============================================================================
def rank(teams, played, rule):
    tab = {t: dict(p=0, w=0, d=0, l=0, gf=0, ga=0, agf=0, xf=0.0, xa=0.0, res=[]) for t in teams}
    for h, a, hs, as_, hx, ax in played:
        for t, gf, ga, xf, xa, away in ((h, hs, as_, hx, ax, 0), (a, as_, hs, ax, hx, 1)):
            r = tab[t]
            r["p"] += 1; r["gf"] += gf; r["ga"] += ga; r["agf"] += gf * away; r["xf"] += xf or 0; r["xa"] += xa or 0
            res = "W" if gf > ga else "D" if gf == ga else "L"
            r[res.lower()] += 1
            r["res"].append(res)
    pts = lambda t: 3 * tab[t]["w"] + tab[t]["d"]
    order = sorted(teams, key=lambda t: -pts(t))
    out, i = [], 0
    while i < len(order):
        j = i
        while j < len(order) and pts(order[j]) == pts(order[i]):
            j += 1
        grp = order[i:j]
        if len(grp) > 1 and rule == "h2h":
            mini = {t: [0, 0] for t in grp}
            for h, a, hs, as_, *_ in played:
                if h in mini and a in mini:
                    for t, gf, ga in ((h, hs, as_), (a, as_, hs)):
                        mini[t][0] += 3 if gf > ga else 1 if gf == ga else 0
                        mini[t][1] += gf - ga
            grp.sort(key=lambda t: (-mini[t][0], -mini[t][1], -(tab[t]["gf"] - tab[t]["ga"]), -tab[t]["gf"]))
        else:
            grp.sort(key=lambda t: (-(tab[t]["gf"] - tab[t]["ga"]), -tab[t]["gf"], -tab[t]["agf"], -tab[t]["w"]))
        out += grp
        i = j
    return out, tab, pts


# =============================================================================
# Database writing
# =============================================================================
def migrate(con):
    for table, cols in NEW_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for c in cols:
            if c not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {c} REAL")
                log.info("  schema: added %s.%s", table, c)


def season_id(con, cid, name, start, end):
    r = con.execute("SELECT season_id FROM seasons WHERE competition_id=? AND name=?", (cid, name)).fetchone()
    if r:
        con.execute("UPDATE seasons SET start_date=COALESCE(?, start_date), end_date=COALESCE(?, end_date) WHERE season_id=?", (start, end, r[0]))
        return r[0]
    return con.execute("INSERT INTO seasons (competition_id, name, start_date, end_date, is_current) VALUES (?,?,?,?,1)",
                       (cid, name, start, end)).lastrowid


def write_season(con, reg, sd, cid, season_name):
    dates = sorted(m["kickoff_utc"][:10] for m in sd.matches.values() if m.get("kickoff_utc"))
    sid = season_id(con, cid, season_name, dates[0] if dates else None, dates[-1] if dates else None)
    con.execute("UPDATE seasons SET is_current = (season_id = ?) WHERE competition_id = ?", (sid, cid))
    existing = {(h, a, st, lg): mid for mid, h, a, st, lg in
                con.execute("SELECT match_id, home_team_id, away_team_id, stage, leg FROM matches WHERE season_id=?", (sid,))}
    mids = list(existing.values())
    if mids:
        q = ",".join("?" * len(mids))
        for t in ("player_match_stats", "team_match_stats", "match_events", "shots", "match_momentum", "match_team_sheets"):
            con.execute(f"DELETE FROM {t} WHERE match_id IN ({q})", mids)
        con.execute(f"DELETE FROM matches WHERE match_id IN ({q})", mids)
    con.execute("DELETE FROM standings WHERE season_id=?", (sid,))
    con.execute("DELETE FROM squad_memberships WHERE season_id=?", (sid,))
    # players first
    used = {p for (_, p) in sd.pms} | {e.get(c) for e in sd.events for c in ("player_id", "related_player_id")} | \
           {s.get("player_id") for s in sd.shots}
    for pid, p in list(reg.new_players.items()):
        if pid not in used or con.execute("SELECT 1 FROM players WHERE player_id=?", (pid,)).fetchone():
            continue
        con.execute("INSERT INTO players (player_id, fpl_code, name, date_of_birth, primary_position) VALUES (?,?,?,?,?)",
                    (pid, p.get("fpl_code"), p["name"], p.get("dob"), p.get("pos")))
    referees = {n: i for i, n in con.execute("SELECT referee_id, name FROM referees")}
    key2mid = {}
    known_first = lambda kv: (kv[1]["home"], kv[1]["away"], kv[1].get("stage"), kv[1].get("leg")) not in existing
    for key, m in sorted(sd.matches.items(), key=known_first):   # re-used ids first, so new ones never collide
        ref = m.get("referee")
        if ref and ref not in referees:
            referees[ref] = con.execute("INSERT INTO referees (name) VALUES (?)", (ref,)).lastrowid
        fid = m.get("fotmob_match_id")
        if fid and con.execute("SELECT 1 FROM matches WHERE fotmob_match_id=?", (fid,)).fetchone():
            fid = None
        status = "finished" if m.get("home_score") is not None else "scheduled"
        keep_id = existing.get((m["home"], m["away"], m.get("stage"), m.get("leg")))   # match ids stay the same between runs
        cur = con.execute("""INSERT INTO matches (match_id, fotmob_match_id, season_id, round_no, stage, leg, kickoff_utc, home_team_id, away_team_id,
                             status, home_score, away_score, ht_home_score, ht_away_score, went_to, home_pens, away_pens, referee_id, source)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (keep_id, fid, sid, m.get("round_no"), m.get("stage"), m.get("leg"), m.get("kickoff_utc"), m["home"], m["away"], status,
                           m.get("home_score"), m.get("away_score"), m.get("ht_home_score"), m.get("ht_away_score"), m.get("went_to"),
                           m.get("home_pens"), m.get("away_pens"), referees.get(ref), "+".join(sorted(m.get("source") or []))))
        key2mid[key] = cur.lastrowid
    pcols = [r[1] for r in con.execute("PRAGMA table_info(player_match_stats)")]
    for (key, pid), d in sd.pms.items():
        if key not in key2mid:
            continue
        row = {k: v for k, v in d.items() if k in pcols}
        row.update(match_id=key2mid[key], player_id=pid, source="+".join(sorted(sd.src[(key, pid)])))
        row.setdefault("minutes_played", 0)
        if (row.get("minutes_played") or 0) == 0 and row.get("is_starter") == 1:
            row["is_starter"] = 0
        con.execute(f"INSERT OR REPLACE INTO player_match_stats ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    tcols = [r[1] for r in con.execute("PRAGMA table_info(team_match_stats)")]
    for (key, tid), d in sd.tms.items():
        if key not in key2mid:
            continue
        row = {k: v for k, v in d.items() if k in tcols and v is not None}
        row.update(match_id=key2mid[key], team_id=tid, period="ALL", source="+".join(sorted(sd.tsrc[(key, tid)])))
        con.execute(f"INSERT OR REPLACE INTO team_match_stats ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    for (key, tid), s in sd.sheets.items():
        if key in key2mid:
            con.execute("INSERT OR REPLACE INTO match_team_sheets VALUES (?,?,?,?,?,?,?)",
                        (key2mid[key], tid, int(tid == sd.matches[key]["home"]), s.get("formation"), None, None, s["source"]))
    ecols = ["match_id", "team_id", "minute", "added_time", "period", "event_type", "player_id", "related_player_id", "detail",
             "home_score_after", "away_score_after", "source"]
    for e in sorted(sd.events, key=lambda e: (str(e["key"]), e["minute"], e.get("added_time") or 0)):
        if e["key"] not in key2mid:
            continue
        e = dict(e, match_id=key2mid[e["key"]], period="1H" if e["minute"] <= 45 else "2H" if e["minute"] <= 90 else "ET")
        con.execute(f"INSERT INTO match_events ({','.join(ecols)}) VALUES ({','.join('?' * len(ecols))})", [e.get(c) for c in ecols])
    scols = ["match_id", "team_id", "player_id", "minute", "added_time", "period", "x", "y", "xg", "xgot", "outcome", "body_part",
             "situation", "is_own_goal", "goal_mouth_y", "goal_mouth_z", "source"]
    for s in sd.shots:
        if s["key"] in key2mid:
            s = dict(s, match_id=key2mid[s["key"]])
            con.execute(f"INSERT INTO shots ({','.join(scols)}) VALUES ({','.join('?' * len(scols))})", [s.get(c) for c in scols])
    for key, minute, value in sd.momentum:
        if key in key2mid and minute is not None and value is not None:
            con.execute("INSERT OR IGNORE INTO match_momentum VALUES (?,?,?)", (key2mid[key], minute, value))
    con.execute("""INSERT INTO squad_memberships (season_id, team_id, player_id, shirt_number, first_match_date, last_match_date)
                   SELECT m.season_id, p.team_id, p.player_id,
                          (SELECT shirt_number FROM player_match_stats x JOIN matches mm USING(match_id)
                           WHERE x.player_id=p.player_id AND x.team_id=p.team_id AND mm.season_id=m.season_id AND shirt_number IS NOT NULL
                           GROUP BY shirt_number ORDER BY COUNT(*) DESC LIMIT 1),
                          MIN(DATE(m.kickoff_utc)), MAX(DATE(m.kickoff_utc))
                   FROM player_match_stats p JOIN matches m USING (match_id) WHERE m.season_id = ?
                   GROUP BY p.team_id, p.player_id""", (sid,))
    # standings after every matchday (league / league phase / groups)
    rule = COMPS[sd.comp]["rule"]
    ms = con.execute("""SELECT m.round_no, m.home_team_id, m.away_team_id, m.home_score, m.away_score, hs.xg, as_.xg
                        FROM matches m
                        LEFT JOIN team_match_stats hs ON hs.match_id=m.match_id AND hs.team_id=m.home_team_id
                        LEFT JOIN team_match_stats as_ ON as_.match_id=m.match_id AND as_.team_id=m.away_team_id
                        WHERE m.season_id=? AND m.home_score IS NOT NULL AND m.round_no IS NOT NULL
                          AND (m.stage IS NULL OR m.stage IN ('League phase','Group stage'))
                        ORDER BY m.kickoff_utc""", (sid,)).fetchall()
    all_teams = sorted({r[0] for r in con.execute("""SELECT home_team_id FROM matches WHERE season_id=? AND (stage IS NULL OR stage IN ('League phase','Group stage'))
                                                      UNION SELECT away_team_id FROM matches WHERE season_id=? AND (stage IS NULL OR stage IN ('League phase','Group stage'))""", (sid, sid))})
    groups = collections.defaultdict(set)
    for m in sd.matches.values():
        if m.get("group"):
            groups[m["group"]] |= {m["home"], m["away"]}
    if ms and all_teams and not sd.partial:
        units = [(g.replace("GROUP_", "Group "), sorted(ts)) for g, ts in groups.items()] or [(None, all_teams)]
        xg_complete = all(r[5] is not None and r[6] is not None for r in ms)
        for gname, teams in units:
            tset = set(teams)
            for r in range(1, max(m[0] for m in ms) + 1):
                played = [m[1:7] for m in ms if m[0] <= r and m[1] in tset]
                order, tab, pts = rank(teams, played, "h2h" if gname else rule)
                for pos, t in enumerate(order, 1):
                    x = tab[t]
                    con.execute("""INSERT INTO standings (season_id, after_round, group_name, team_id, position, played, won, drawn, lost,
                                   goals_for, goals_against, goal_diff, points, form, xg_for, xg_against) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (sid, r, gname, t, pos, x["p"], x["w"], x["d"], x["l"], x["gf"], x["ga"], x["gf"] - x["ga"], pts(t),
                                 "".join(x["res"][-5:]), round(x["xf"], 2) if xg_complete else None, round(x["xa"], 2) if xg_complete else None))
    return sid, key2mid



# =============================================================================
# Opta fill: La Liga, Serie A and Champions League player / team / shot / event detail
# (works directly on the database: fills empty cells and adds missing rows only)
# =============================================================================
OPTA_DETAIL = ("LALIGA", "SERIEA", "UCL")   # player, team, shot and event detail from Opta after each rebuild
OPTA_FILES = ("opta_fixtures", "opta_lineups", "opta_player_stats", "opta_shot_events", "opta_events")
OPTA_SRC = "opta (pannadata)"
# player_match_stats column <- Opta stat (beyond update_db.OPTA_FILL / OPTA_GK_FILL)
OPTA_EXTRA = {
    "own_goals": lambda o: o["ownGoals"], "penalty_goals": lambda o: o["attPenGoal"],
    "penalties_missed": lambda o: o["attPenMiss"] + o["attPenPost"] + o["attPenTarget"],
    "yellow_cards": lambda o: o["yellowCard"] + o["secondYellow"], "red_cards": lambda o: o["redCard"],
}
# team_match_stats column <- sum over the team's players
TEAM_SUM = {
    "passes_total": "totalPass", "passes_accurate": "accuratePass", "long_balls_total": "totalLongBalls",
    "long_balls_accurate": "accurateLongBalls", "crosses_total": "totalCross", "crosses_accurate": "accurateCross",
    "touches_opp_box": "touchesInOppBox", "offsides": "totalOffside", "tackles_won": "wonTackle", "interceptions": "interception",
    "blocks": "outfielderBlock", "clearances": "totalClearance", "keeper_saves": "saves", "duels_won": "duelWon",
    "aerial_duels_won": "aerialWon", "dribbles_succeeded": "wonContest", "dribbles_attempted": "totalContest", "fouls": "fouls",
    "corners": "cornerTaken", "total_shots": "totalScoringAtt", "shots_on_target": "ontargetScoringAtt",
    "shots_off_target": "shotOffTarget", "shots_blocked": "blockedScoringAtt", "hit_woodwork": "hitWoodwork",
    "shots_inside_box": "attemptsIbox", "shots_outside_box": "attemptsObox", "big_chances_missed": "bigChanceMissed",
    "throw_ins": "totalThrows", "passes_own_half": "accurateBackZonePass",
}
PLAYER_COLS_NEEDED = sorted({c for c in re.findall(r'o\["(\w+)"\]', open(__file__, encoding="utf-8").read())}
                            | set(TEAM_SUM.values()) | {"bigChanceScored", "duelLost", "aerialLost", "yellowCard", "secondYellow", "redCard"})
COUNTRY_TZ = {"England": "Europe/London", "Scotland": "Europe/London", "Wales": "Europe/London", "Portugal": "Europe/Lisbon",
              "Spain": "Europe/Madrid", "Italy": "Europe/Rome", "Greece": "Europe/Athens", "Cyprus": "Asia/Nicosia",
              "Turkey": "Europe/Istanbul", "Türkiye": "Europe/Istanbul", "Ukraine": "Europe/Kyiv", "Azerbaijan": "Asia/Baku",
              "Kazakhstan": "Asia/Almaty", "Israel": "Asia/Jerusalem", "Finland": "Europe/Helsinki", "Romania": "Europe/Bucharest",
              "Bulgaria": "Europe/Sofia", "Moldova": "Europe/Chisinau", "Belarus": "Europe/Minsk", "Russia": "Europe/Moscow"}
OPTA_SHOT_OUT = {13: "missed", 14: "woodwork", 15: "saved", 16: "goal"}
OPTA_SHOT_SIT = {"OpenPlay": "open_play", "Corner": "corner", "SetPiece": "set_piece", "Penalty": "penalty", "FastBreak": "fast_break",
            "DirectFreekick": "free_kick", "ThrowinSetPiece": "throw_in", "FreeKick": "free_kick"}
OPTA_SHOT_BODY = {"RightFoot": "right_foot", "LeftFoot": "left_foot", "Head": "header"}
POS_SUB = {"Goalkeeper": "GK", "Defender": "DF", "Wing Back": "DF", "Midfielder": "MF", "Defensive Midfielder": "MF",
           "Attacking Midfielder": "MF", "Forward": "FW", "Striker": "FW"}


def opta_display_name(r):
    """The name a player is usually shown under: Opta's known name, else its short name with the first name written out
    ('E. Bailly' -> 'Eric Bailly'), never the full legal name."""
    kn = r.get("known_name")
    if isinstance(kn, str) and kn.strip():
        return kn.strip()
    pn = str(r.get("player_name") or "").strip()
    m = re.match(r"^(\w+)\.\s*(.+)$", pn)
    fn = r.get("first_name")
    if m and isinstance(fn, str) and fn.split() and not re.search(r"(^|\s)\w\.", m.group(2)):
        ini = fold(m.group(1))
        tok = next((t for t in fn.split() if fold(t) and ini and fold(t)[0].startswith(ini[0][:1])), fn.split()[0])
        return f"{tok} {m.group(2)}"
    return pn or r.get("full")


def detail_pos(pos, side):
    """Opta position + side -> the detailed codes used in player_match_stats ('CB', 'LW', ...)."""
    s = str(side or "").strip().lower()
    lr = "L" if s == "left" else "R" if s == "right" else "C"
    table = {"Goalkeeper": {"L": "GK", "R": "GK", "C": "GK"}, "Defender": {"L": "LB", "R": "RB", "C": "CB"},
             "Wing Back": {"L": "WB", "R": "WB", "C": "WB"}, "Defensive Midfielder": {"L": "DM", "R": "DM", "C": "DM"},
             "Midfielder": {"L": "LM", "R": "RM", "C": "CM"}, "Attacking Midfielder": {"L": "LW", "R": "RW", "C": "AM"},
             "Forward": {"L": "LW", "R": "RW", "C": "FW"}, "Striker": {"L": "FW", "R": "FW", "C": "FW"}}
    return table.get(pos, {}).get(lr)


def read_opta(paths, code, season):
    """{name: DataFrame} of one competition-season; paths = {name: local parquet path}."""
    import pyarrow.dataset as pads
    flt = (pads.field("competition") == code) & (pads.field("season") == season)
    out = {}
    for name, p in paths.items():
        ds = pads.dataset(str(p))
        cols = None
        if name == "opta_player_stats":
            have = set(ds.schema.names)
            cols = [c for c in ["match_id", "player_id", "player_name", "first_name", "last_name", "known_name", "dob_raw", "team_id",
                                "team_formation", "position", "position_side", "shirt_number", "minsPlayed", "gameStarted", "captain"]
                    + PLAYER_COLS_NEEDED if c in have]
            cols = list(dict.fromkeys(cols))
        out[name] = ds.to_table(filter=flt, columns=cols).to_pandas()
    return out


def disp(m, period):
    """Opta elapsed minute -> (display minute, added time) as stored in football.db."""
    d = int(m) + 1
    cap = {"1H": 45, "2H": 90, "ET": 120}[period]
    return (cap, d - cap) if d > cap else (d, None)


def shot_periods(s, ht_total, et):
    """Period of each shot of one match (rows in event order). Opta restarts the clock at 45:00 / 90:00 / 105:00, so the
    half-time boundary is where the minute drops, or else where the event counter jumps most (the break), checked
    against the half-time score."""
    mins = s.minute.tolist()
    eids = s.eid.tolist()
    goal = s.is_goal.tolist()
    n = len(mins)
    if not n:
        return []

    def boundary(lo_min, hi_min, start):
        # first index >= start that belongs to the next period
        drop = [i for i in range(max(start, 1), n) if mins[i] < mins[i - 1] and mins[i - 1] >= lo_min]
        if drop:
            return drop[0]
        last_before = max([i for i in range(start, n) if mins[i] < lo_min], default=start - 1)
        first_after = min([i for i in range(start, n) if mins[i] >= hi_min] + [n])
        cands = list(range(last_before + 1, first_after + 1))
        cands = [c for c in cands if c >= start]
        if not cands:
            return n
        if len(cands) == 1:
            return cands[0]
        # rate of the event counter in this match
        ts = [mins[i] * 60 for i in range(n)]
        rates = [(eids[i] - eids[i - 1]) / (ts[i] - ts[i - 1]) for i in range(1, n) if 0 < ts[i] - ts[i - 1] and mins[i] < lo_min]
        rate = sorted(rates)[len(rates) // 2] if rates else 15

        def excess(c):
            if c == 0 or c >= n:
                return -1e18
            return (eids[c] - eids[c - 1]) - rate * max(ts[c] - ts[c - 1], 0)
        return max(cands, key=excess)

    b1 = boundary(45, 53, 0)
    if ht_total is not None:   # the first ht_total goals in event order are the first-half goals
        gi = [i for i in range(n) if goal[i]]
        if len(gi) >= ht_total:
            lo = gi[ht_total - 1] + 1 if ht_total else 0
            hi = gi[ht_total] if len(gi) > ht_total else n
            if not lo <= b1 <= hi:
                b1 = min(max(b1, lo), hi)
    per = ["1H" if i < b1 else "2H" for i in range(n)]
    if et:
        b2 = boundary(90, 98, b1)
        per = [p if i < b2 else "ET" for i, p in enumerate(per)]
    return per


class OptaFill:
    def __init__(self, con, reg):
        self.con = con
        self.reg = reg
        self.migrate()
        self.opid2pid = {o: p for p, o in con.execute("SELECT player_id, opta_player_id FROM players WHERE opta_player_id IS NOT NULL")}
        self.otid2tid = {o: t for t, o in con.execute("SELECT team_id, opta_team_id FROM teams WHERE opta_team_id IS NOT NULL")}
        self.votes = collections.defaultdict(collections.Counter)
        self.pcols = [r[1] for r in con.execute("PRAGMA table_info(player_match_stats)")]
        self.tcols = [r[1] for r in con.execute("PRAGMA table_info(team_match_stats)")]
        self.dob = {p: d for p, d in con.execute("SELECT player_id, date_of_birth FROM players WHERE date_of_birth IS NOT NULL")}
        self.stats = collections.Counter()
        self.agree = collections.Counter()
        self.maybe_orphans = set()

    def migrate(self):
        for table, col in (("players", "opta_player_id"), ("teams", "opta_team_id")):
            if col not in {r[1] for r in self.con.execute(f"PRAGMA table_info({table})")}:
                self.con.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
                self.con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS ux_{table}_{col} ON {table}({col})")
                log.info("  schema: added %s.%s", table, col)

    # ------------------------------------------------------------------ mapping
    def season_id(self, cid, season_name):
        r = self.con.execute("SELECT season_id FROM seasons WHERE competition_id=? AND name=?", (cid, season_name)).fetchone()
        return r[0] if r else None

    def map_teams(self, fx, sid, country):
        names = {}
        for n, t in zip(pd.concat([fx.home_team, fx.away_team]), pd.concat([fx.home_team_id, fx.away_team_id])):
            names[t] = n
        cands = {r[0] for r in self.con.execute("SELECT home_team_id FROM matches WHERE season_id=? UNION SELECT away_team_id FROM matches WHERE season_id=?", (sid, sid))} if sid else set()
        tmap = {}
        for ot, n in names.items():
            tid = self.otid2tid.get(ot)
            if tid is None and cands:
                tid = self.reg.resolve_in(n, cands)
            if tid is None and not cands:
                tid = self.reg.team(n, country)
                if self.reg.tcountry.get(tid) is None and CLUB_COUNTRY.get(self.reg.tname(tid)):
                    self.reg.tcountry[tid] = CLUB_COUNTRY[self.reg.tname(tid)]
                    self.con.execute("UPDATE teams SET country=? WHERE team_id=?", (self.reg.tcountry[tid], tid))
            if tid is not None:
                tmap[ot] = tid
        # one Opta club per database club: keep the closest name
        by_tid = collections.defaultdict(list)
        for ot, tid in tmap.items():
            by_tid[tid].append(ot)
        for tid, ots in by_tid.items():
            if len(ots) > 1:
                keep = max(ots, key=lambda o: (o in self.otid2tid, SequenceMatcher(None, tkey(names[o]), tkey(self.reg.tname(tid))).ratio()))
                for o in ots:
                    if o != keep:
                        del tmap[o]
        return tmap, names

    def save_team_ids(self, tmap):
        for ot, tid in tmap.items():
            if self.otid2tid.get(ot) != tid and ot not in self.otid2tid:
                cur = self.con.execute("SELECT opta_team_id FROM teams WHERE team_id=?", (tid,)).fetchone()
                if cur and cur[0] is None:
                    self.con.execute("UPDATE teams SET opta_team_id=? WHERE team_id=?", (ot, tid))
                self.otid2tid[ot] = tid

    def map_matches(self, fx, sid, tmap):
        rows = self.con.execute("SELECT match_id, home_team_id, away_team_id, kickoff_utc, home_score, away_score, stage FROM matches WHERE season_id=?",
                                (sid,)).fetchall()
        by_pair = collections.defaultdict(list)
        for r in rows:
            by_pair[(r[1], r[2])].append(r)
        out = {}
        for f in fx.itertuples():
            h, a = tmap.get(f.home_team_id), tmap.get(f.away_team_id)
            c = by_pair.get((h, a), [])
            if not c:
                continue
            d = str(f.match_date)[:10]
            best = min(c, key=lambda r: abs((datetime.fromisoformat(r[3][:10]) - datetime.fromisoformat(d)).days) if r[3] else 99)
            if len(c) > 1 and best[3] and abs((datetime.fromisoformat(best[3][:10]) - datetime.fromisoformat(d)).days) > 3:
                continue
            out[f.match_id] = best[0]
        return out

    # ------------------------------------------------------------------ players
    @staticmethod
    def opta_people(lu, ps):
        """Line-up rows joined with the player's stats; names in three spellings."""
        ps = ps.drop_duplicates(["match_id", "player_id"])
        keep = [c for c in ps.columns if c not in ("player_name", "team_id", "position", "position_side", "shirt_number", "captain", "known_name")]
        m = lu.merge(ps[keep], how="left", on=["match_id", "player_id"])
        def full(r):
            if isinstance(r.get("known_name"), str) and r["known_name"].strip():
                return r["known_name"].strip()
            fn, ln = r.get("first_name"), r.get("last_name")
            if isinstance(fn, str) and isinstance(ln, str):
                return f"{fn} {ln}".strip()
            return r["player_name"]
        recs = m.to_dict("records")
        for r in recs:
            r["full"] = full(r)
            fn, ln = r.get("first_name"), r.get("last_name")
            r["alt"] = f"{fn.split()[0]} {ln.split()[0]}" if isinstance(fn, str) and isinstance(ln, str) and fn.split() and ln.split() else r["player_name"]
            mins = num(r.get("minsPlayed"))
            r["mins"] = mins if mins is not None else (num(r.get("minutes_played")) or 0)
        return recs

    def sim(self, r, pid):
        n = self.reg.pname.get(pid, "")
        return max(name_sim(r["full"], n), name_sim(r["player_name"], n), name_sim(r["alt"], n))

    def pair(self, orows, drows, shirts=None, statless=None):
        """Pair Opta line-up rows with database rows of the same match and team. Returns {opta index: pid}."""
        out, used = {}, set()
        for i, r in enumerate(orows):   # links already known
            p = self.opid2pid.get(r["player_id"])
            if p is not None and p in drows and p not in used:
                out[i] = p
                used.add(p)
        pairs = []
        for i, r in enumerate(orows):
            if i in out:
                continue
            for p, mins in drows.items():
                if p in used:
                    continue
                s = self.sim(r, p)
                dm = abs((r["mins"] or 0) - (mins or 0))
                if (s >= 0.5 and dm <= 3) or s >= 0.85:
                    pairs.append((-(s - dm / 100), i, p))
        for _, i, p in sorted(pairs):
            if i in out or p in used:
                continue
            out[i] = p
            used.add(p)
        # second pass: same minutes, weaker name (accents, nicknames) for players who played
        rest = [(i, r) for i, r in enumerate(orows) if i not in out and (r["mins"] or 0) > 0]
        for i, r in rest:
            c = [(self.sim(r, p), p) for p, mins in drows.items() if p not in used and (mins or 0) > 0 and abs((mins or 0) - r["mins"]) <= 1]
            c = [x for x in c if x[0] >= 0.3]
            if len(c) == 1:
                out[i] = c[0][1]
                used.add(c[0][1])
        # third pass: same shirt number and minutes
        if shirts:
            for i, r in enumerate(orows):
                if i in out or num(r.get("shirt_number")) is None or ((r["mins"] or 0) <= 0 and not statless):
                    continue
                c = [p for p, mins in drows.items() if p not in used and shirts.get(p) == num(r["shirt_number"])
                     and (abs((mins or 0) - r["mins"]) <= 3 or p in (statless or ()))]
                if len(c) == 1:
                    out[i] = c[0]
                    used.add(c[0])
        # last: one player left on each side with about the same minutes
        oi = [i for i, r in enumerate(orows) if i not in out and (r["mins"] or 0) > 0]
        dp = [p for p, mins in drows.items() if p not in used and (mins or 0) > 0]
        if len(oi) == 1 and len(dp) == 1 and abs((drows[dp[0]] or 0) - orows[oi[0]]["mins"]) <= 5:
            out[oi[0]] = dp[0]
        return out

    def link_votes(self, orows, pairs):
        for i, p in pairs.items():
            self.votes[orows[i]["player_id"]][p] += 1

    def merge_duplicates(self):
        """Database players paired with the same Opta player in different matches are one person (e.g. the same
        footballer loaded once from Premier League and once from La Liga sources): merge them."""
        merged = 0
        for o, cnt in self.votes.items():
            pids = [p for p, _ in cnt.most_common()]
            if o in self.opid2pid and self.opid2pid[o] in pids:
                pids.remove(self.opid2pid[o])
                pids.insert(0, self.opid2pid[o])
            pids = [p for p in pids if self.con.execute("SELECT 1 FROM players WHERE player_id=?", (p,)).fetchone()]
            if len(pids) < 2:
                continue
            keep = pids[0]
            for drop in pids[1:]:
                if name_sim(self.reg.pname.get(keep, ""), self.reg.pname.get(drop, "")) < 0.6 and cnt[drop] < 2:
                    continue
                if self.merge_player(keep, drop):
                    merged += 1
                    cnt[keep] += cnt.pop(drop, 0)
        if merged:
            self.stats["duplicate players merged"] += merged
        return merged

    def merge_player(self, keep, drop):
        con = self.con
        if con.execute("""SELECT 1 FROM player_match_stats a JOIN player_match_stats b ON a.match_id=b.match_id
                          WHERE a.player_id=? AND b.player_id=?""", (keep, drop)).fetchone():
            return False
        cur = con.execute("SELECT * FROM players WHERE player_id IN (?,?)", (keep, drop))
        cols = [c[0] for c in cur.description]
        rows = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
        k, d = rows[keep], rows[drop]
        con.execute("UPDATE player_match_stats SET player_id=? WHERE player_id=?", (keep, drop))
        con.execute("UPDATE match_events SET player_id=? WHERE player_id=?", (keep, drop))
        con.execute("UPDATE match_events SET related_player_id=? WHERE related_player_id=?", (keep, drop))
        con.execute("UPDATE shots SET player_id=? WHERE player_id=?", (keep, drop))
        con.execute("DELETE FROM squad_memberships WHERE player_id=?", (drop,))
        con.execute("DELETE FROM players WHERE player_id=?", (drop,))
        upd = {c: d[c] for c in cols if c not in ("player_id", "name") and k[c] is None and d[c] is not None}
        abbrev = lambda n: bool(re.match(r"^\w\.\s", n or ""))
        if abbrev(k["name"]) and not abbrev(d["name"]):
            upd["name"] = d["name"]
        if upd:
            con.execute(f"UPDATE players SET {', '.join(c + '=?' for c in upd)} WHERE player_id=?", list(upd.values()) + [keep])
        for o, p in list(self.opid2pid.items()):
            if p == drop:
                self.opid2pid[o] = keep
        if d.get("fpl_code") is not None:
            self.reg.by_fpl[d["fpl_code"]] = keep
        self.reg.pname[keep] = upd.get("name", k["name"])
        self.reg.pname.pop(drop, None)
        self.merged_any = True
        return True

    def settle_links(self):
        """Store each Opta player's database player (most votes, one to one)."""
        self.merge_duplicates()
        taken = {p: o for o, p in self.opid2pid.items()}
        cand = sorted(((-c, o, p) for o, cnt in self.votes.items() for p, c in cnt.items()))
        for _, o, p in cand:
            if o in self.opid2pid or p in taken or p not in self.reg.pname:
                continue
            self.opid2pid[o] = p
            taken[p] = o
            self.con.execute("UPDATE players SET opta_player_id=? WHERE player_id=? AND opta_player_id IS NULL", (o, p))
        self.votes.clear()

    def player_for(self, r, tid, club_pids):
        """Database player for an Opta player not paired in this match: a known link, a same-birthday or same-club
        name match, else a new player."""
        o = r["player_id"]
        if o in self.opid2pid:
            return self.opid2pid[o]
        dob = str(r.get("dob_raw") or "")[:10] or None
        best, bs = None, 0
        taken = set(self.opid2pid.values())
        if dob:
            for p, d in self.dob.items():
                if str(d)[:10] == dob and p not in taken:
                    s = self.sim(r, p)
                    if s > bs:
                        best, bs = p, s
            if best is not None and bs >= 0.5:
                return self._link(o, best)
            best, bs = None, 0
        for p in club_pids:
            if p in taken:
                continue
            s = self.sim(r, p)
            if s > bs:
                best, bs = p, s
        if best is not None and bs >= 0.85:
            return self._link(o, best)
        pid = self.reg.next_pid
        self.reg.next_pid += 1
        name = opta_display_name(r)
        pos = r.get("position") if r.get("position") != "Substitute" else r.get("sub_position")
        self.con.execute("INSERT INTO players (player_id, name, date_of_birth, primary_position, opta_player_id) VALUES (?,?,?,?,?)",
                         (pid, name, dob, POS_SUB.get(pos), o))
        self.reg.pname[pid] = name
        self.opid2pid[o] = pid
        if dob:
            self.dob[pid] = dob
        self.stats["new players"] += 1
        return pid

    def tidy_names(self, people):
        """Abbreviated names ('H. Kane', from line-up feeds) become the usual display name ('Harry Kane') when Opta's
        name for the same player confirms the surname."""
        abbrev = re.compile(r"^\w+\.\s")
        seen = set()
        for r in people:
            pid = self.opid2pid.get(r["player_id"])
            if pid is None or pid in seen:
                continue
            seen.add(pid)
            cur = self.reg.pname.get(pid)
            if not cur:
                continue
            new = opta_display_name(r)
            if not new or new == cur or abbrev.match(new):
                continue
            if not abbrev.match(cur):
                continue
            rest = fold(abbrev.sub("", cur))
            if not rest or not set(rest) <= set(fold(new)):
                continue
            self.con.execute("UPDATE players SET name=? WHERE player_id=?", (new, pid))
            self.reg.pname[pid] = new
            self.stats["player names tidied"] += 1

    def _link(self, o, p):
        self.opid2pid[o] = p
        self.con.execute("UPDATE players SET opta_player_id=? WHERE player_id=? AND opta_player_id IS NULL", (o, p))
        return p

    # ------------------------------------------------------------------ one season
    def load(self, comp_key, season_name, frames, cid, create=False, country=None, add_fixtures=False):
        """Map one competition-season. Returns a context dict or None."""
        fx = frames["opta_fixtures"]
        if not len(fx):
            return None
        sid = self.season_id(cid, season_name)
        if sid is None and not create:
            return None
        if comp_key == "UCL":   # qualifying rounds are not part of the database
            st = self.con.execute("SELECT MIN(kickoff_utc) FROM matches WHERE season_id=?", (sid,)).fetchone()[0] if sid else None
            if st:
                lo = (datetime.fromisoformat(st[:10]) - pd.Timedelta(days=3)).strftime("%Y-%m-%d")
                fx = fx[fx.match_date.str[:10] >= lo]
            else:
                fx = fx[fx.match_week.notna() | (fx.match_date.str[:7] >= f"{season_name[:4]}-10")]
            frames["opta_fixtures"] = fx
        tmap, tnames = self.map_teams(fx, sid, country)
        if sid is None:
            sid = self.create_season(comp_key, cid, season_name, fx, tmap)
        self.save_team_ids(tmap)
        mmap = self.map_matches(fx, sid, tmap)
        if add_fixtures:
            self.add_fixtures(comp_key, sid, season_name, fx, tmap, mmap)
        return dict(sid=sid, tmap=tmap, mmap=mmap, tnames=tnames, fx=fx, comp=comp_key)

    def link(self, ctx, frames):
        """Pair Opta players with existing database rows (votes for the Opta id -> player id links)."""
        lu, ps = frames["opta_lineups"], frames["opta_player_stats"]
        people = self.opta_people(lu[lu.match_id.isin(ctx["mmap"].keys())], ps)
        by = collections.defaultdict(list)
        for r in people:
            by[(r["match_id"], r["team_id"])].append(r)
        for (om, ot), orows in by.items():
            mid, tid = ctx["mmap"].get(om), ctx["tmap"].get(ot)
            if mid is None or tid is None:
                continue
            rows = self.con.execute("SELECT player_id, minutes_played, shirt_number, touches IS NULL AND passes_total IS NULL FROM player_match_stats WHERE match_id=? AND team_id=?", (mid, tid)).fetchall()
            if rows:
                self.link_votes(orows, self.pair(orows, {r[0]: r[1] for r in rows}, {r[0]: r[2] for r in rows if r[2] is not None},
                                                 {r[0] for r in rows if r[3]}))

    def create_season(self, comp_key, cid, season_name, fx, tmap):
        cfg = COMPS[comp_key]
        fx = fx.copy()
        if comp_key == "UCL":   # league phase onwards (qualifiers are not part of the database)
            fx = fx[fx.match_week.notna() | (fx.match_date.str[:7] >= f"{season_name[:4]}-10")]
        dates = sorted(fx.match_date.str[:10])
        sid = self.con.execute("INSERT INTO seasons (competition_id, name, start_date, end_date, is_current) VALUES (?,?,?,?,1)",
                               (cid, season_name, dates[0], dates[-1])).lastrowid
        self.con.execute("UPDATE seasons SET is_current = (season_id = ?) WHERE competition_id = ?", (sid, cid))
        n = sum(1 for f in fx.itertuples() if self.insert_fixture(comp_key, sid, season_name, f, tmap) is not None)
        self.set_legs(sid)
        log.info("  %s %s: season added with %d matches from the Opta fixture list", cfg["name"], season_name, n)
        return sid

    def kickoff(self, comp_key, f, home):
        tz = COMPS[comp_key].get("tz") if comp_key != "UCL" else COUNTRY_TZ.get(self.reg.tcountry.get(home), "Europe/Paris")
        if isinstance(f.local_date, str) and isinstance(f.local_time, str) and f.local_time[:5]:
            return to_utc(f.local_date, str(f.local_time)[:5], tz)
        return f"{str(f.match_date)[:10]} 00:00"

    def insert_fixture(self, comp_key, sid, season_name, f, tmap):
        h, a = tmap.get(f.home_team_id), tmap.get(f.away_team_id)
        if h is None or a is None:
            return None
        hs, as_ = num(f.home_score), num(f.away_score)
        played = f.match_status == "Played" and hs is not None
        stage = None
        if comp_key == "UCL":
            stage = "League phase" if pd.notna(f.match_week) else ucl_stage_from_date(str(f.match_date)[:10], int(season_name[:4]))
        return self.con.execute("""INSERT INTO matches (season_id, round_no, stage, kickoff_utc, home_team_id, away_team_id, status, home_score, away_score,
                                   ht_home_score, ht_away_score, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (sid, int(f.match_week) if pd.notna(f.match_week) else None, stage, self.kickoff(comp_key, f, h), h, a,
                                 "finished" if played else "scheduled", hs if played else None, as_ if played else None,
                                 num(f.home_score_ht) if played else None, num(f.away_score_ht) if played else None, "opta")).lastrowid

    def set_legs(self, sid):
        """Two-legged knockout ties: leg 1 and 2 by date (the final is one match)."""
        rows = self.con.execute("""SELECT match_id, home_team_id, away_team_id, stage, kickoff_utc FROM matches WHERE season_id=? AND stage IS NOT NULL
                                   AND stage NOT IN ('League phase','Group stage','Final') AND leg IS NULL ORDER BY kickoff_utc""", (sid,)).fetchall()
        ties = collections.defaultdict(list)
        for mid, h, a, st, ko in rows:
            ties[(frozenset((h, a)), st)].append(mid)
        for mids in ties.values():
            if len(mids) == 2:
                for leg, mid in enumerate(mids, 1):
                    self.con.execute("UPDATE matches SET leg=? WHERE match_id=?", (leg, mid))

    def add_fixtures(self, comp_key, sid, season_name, fx, tmap, mmap):
        """Matches Opta lists that the database does not have yet (e.g. Champions League knockout ties without a
        football-data.org key)."""
        n = 0
        for f in fx.itertuples():
            if f.match_id in mmap:
                continue
            mid = self.insert_fixture(comp_key, sid, season_name, f, tmap)
            if mid is not None:
                mmap[f.match_id] = mid
                n += 1
        if n:
            self.set_legs(sid)
            self.stats["fixtures added"] += n
        return n

    def fill(self, ctx, frames, add_results=True):
        """Fill one mapped competition-season. add_results=False: only matches the database already has as finished."""
        con = self.con
        lu, ps, sh, ev, fx = (frames[k] for k in ("opta_lineups", "opta_player_stats", "opta_shot_events", "opta_events", "opta_fixtures"))
        mmap, tmap = ctx["mmap"], ctx["tmap"]
        fxi = fx.set_index("match_id")
        num_cols = [c for c in ps.columns if ps[c].dtype.kind in "fi"]
        ps = ps.copy()
        ps[num_cols] = ps[num_cols].fillna(0)
        people = self.opta_people(lu[lu.match_id.isin(mmap.keys())], ps)
        by_match = collections.defaultdict(list)
        for r in people:
            by_match[r["match_id"]].append(r)
        sh = sh.copy()
        sh["eid"] = pd.to_numeric(sh.event_id, errors="coerce")
        sh = sh.sort_values(["match_id", "eid"])
        sh_by = {k: g for k, g in sh.groupby("match_id")}
        ev_by = {k: g for k, g in ev.groupby("match_id")}
        # each player's usual position this season (for substitutes, whom Opta lists as 'Substitute')
        st = lu[lu.position.notna() & (lu.position != "Substitute")]
        usual = {p: detail_pos(*k) for p, k in st.groupby("player_id").apply(lambda g: tuple(g.groupby(["position", "position_side"]).size().idxmax())).items()} if len(st) else {}
        club_pids = collections.defaultdict(set)
        for t, p in con.execute("SELECT DISTINCT team_id, player_id FROM player_match_stats"):
            club_pids[t].add(p)
        refs = {n: i for i, n in con.execute("SELECT referee_id, name FROM referees")}
        for om, mid in mmap.items():
            f = fxi.loc[om] if om in fxi.index else None
            if isinstance(f, pd.DataFrame):
                f = f.iloc[0]
            m = con.execute("SELECT home_team_id, away_team_id, home_score, away_score, ht_home_score, ht_away_score, referee_id, attendance, went_to, status FROM matches WHERE match_id=?", (mid,)).fetchone()
            home, away, hs, as_, hth, hta, ref, att, went, status = m
            if f is not None and status != "finished" and add_results and ctx.get("comp"):
                ko = self.kickoff(ctx["comp"], f, home)
                if ko and not ko.endswith("00:00"):
                    if con.execute("UPDATE matches SET kickoff_utc=? WHERE match_id=? AND COALESCE(kickoff_utc,'') != ?", (ko, mid, ko)).rowcount:
                        self.stats["kick-off times updated"] += 1
            if f is not None:
                # results of matches the database still shows as scheduled (current season)
                if add_results and status != "finished" and f.match_status == "Played" and num(f.home_score) is not None:
                    hs, as_ = int(num(f.home_score)), int(num(f.away_score))
                    con.execute("UPDATE matches SET status='finished', home_score=?, away_score=? WHERE match_id=?", (hs, as_, mid))
                    status = "finished"
                    self.stats["results added"] += 1
                if hth is None and num(f.home_score_ht) is not None and status == "finished" \
                        and (num(f.home_score), num(f.away_score)) == (hs, as_):
                    hth, hta = int(num(f.home_score_ht)), int(num(f.away_score_ht))
                    con.execute("UPDATE matches SET ht_home_score=?, ht_away_score=? WHERE match_id=?", (hth, hta, mid))
                    self.stats["half-time scores"] += 1
                rn = f.referee_name if isinstance(f.referee_name, str) and f.referee_name.strip() else None
                if ref is None and rn and status == "finished":
                    if rn not in refs:
                        refs[rn] = con.execute("INSERT INTO referees (name) VALUES (?)", (rn,)).lastrowid
                    con.execute("UPDATE matches SET referee_id=? WHERE match_id=?", (refs[rn], mid))
                    self.stats["referees"] += 1
                if att is None and num(f.attendance) and status == "finished":
                    con.execute("UPDATE matches SET attendance=? WHERE match_id=?", (int(num(f.attendance)), mid))
                    self.stats["attendances"] += 1
            if status != "finished" or om not in by_match:
                continue
            self.stats["matches with Opta data"] += 1
            # ---------------- players
            omap = {}       # opta player id -> pid in this match
            orow_of = {}    # pid -> Opta row
            orows_all = by_match[om]
            sidebyteam = collections.defaultdict(list)
            for r in orows_all:
                sidebyteam[r["team_id"]].append(r)
            gk_rows = {}
            for ot, orows in sidebyteam.items():
                tid = tmap.get(ot)
                if tid not in (home, away):
                    continue
                cur = con.execute("SELECT * FROM player_match_stats WHERE match_id=? AND team_id=?", (mid, tid))
                cols = [c[0] for c in cur.description]
                db = {r[cols.index("player_id")]: dict(zip(cols, r)) for r in cur.fetchall()}
                nostats = lambda d: d.get("touches") is None and d.get("passes_total") is None
                by_shirt = collections.defaultdict(list)
                for p_, d_ in db.items():
                    if d_.get("shirt_number") is not None:
                        by_shirt[d_["shirt_number"]].append(p_)
                for ps_ in by_shirt.values():   # the same player twice (a line-up-only row beside the full one)
                    if len(ps_) > 1 and any(not nostats(db[p_]) for p_ in ps_):
                        for p_ in [p_ for p_ in ps_ if nostats(db[p_])]:
                            con.execute("DELETE FROM player_match_stats WHERE match_id=? AND player_id=?", (mid, p_))
                            del db[p_]
                            self.maybe_orphans.add(p_)
                            self.stats["duplicate line-up rows removed"] += 1
                drows = {p: d["minutes_played"] for p, d in db.items()}
                statless = {p for p, d in db.items() if nostats(d)}
                pairs = self.pair(orows, drows, {p: d["shirt_number"] for p, d in db.items() if d.get("shirt_number") is not None}, statless) if db else {}
                db_played = sum(1 for d in db.values() if (d["minutes_played"] or 0) > 0)
                db_bench = sum(1 for d in db.values() if (d["minutes_played"] or 0) == 0)
                o_played = sum(1 for r in orows if (r["mins"] or 0) > 0)
                for i, r in enumerate(orows):
                    played = (r["mins"] or 0) > 0
                    if i in pairs:
                        pid = pairs[i]
                        if self.opid2pid.get(r["player_id"]) is None and pid not in set(self.opid2pid.values()):
                            self._link(r["player_id"], pid)
                        omap[r["player_id"]] = pid
                        orow_of[pid] = r
                        self.update_row(mid, pid, db[pid], r, usual)
                        if self.row_pos(r, usual, db[pid]) == "GK" and played:
                            gk_rows[pid] = (tid, r)
                        continue
                    # not in the database for this match
                    if db and played and db_played >= o_played:
                        self.stats["Opta players left unmatched"] += 1
                        continue
                    if db and not played and db_bench > 0:
                        continue
                    pid = self.player_for(r, tid, club_pids[tid])
                    if con.execute("SELECT 1 FROM player_match_stats WHERE match_id=? AND player_id=?", (mid, pid)).fetchone():
                        self.stats["Opta players left unmatched"] += 1
                        continue
                    omap[r["player_id"]] = pid
                    self.insert_row(mid, pid, tid, r, usual)
                    club_pids[tid].add(pid)
                    if self.row_pos(r, usual, {}) == "GK" and played:
                        gk_rows[pid] = (tid, r)
                # shirt numbers filled just now can reveal a line-up-only duplicate of a paired player
                shirts = collections.defaultdict(list)
                for p_, sn, t_, pa_ in con.execute("SELECT player_id, shirt_number, touches IS NULL AND passes_total IS NULL, source FROM player_match_stats WHERE match_id=? AND team_id=? AND shirt_number IS NOT NULL", (mid, tid)):
                    shirts[sn].append((p_, t_))
                for lst in shirts.values():
                    if len(lst) > 1 and any(not t_ for _, t_ in lst):
                        for p_, t_ in lst:
                            if t_ and p_ not in omap.values():
                                con.execute("DELETE FROM player_match_stats WHERE match_id=? AND player_id=?", (mid, p_))
                                self.maybe_orphans.add(p_)
                                self.stats["duplicate line-up rows removed"] += 1
            self.fix_goals(mid, home, away, hs, as_, orow_of)
            # ---------------- shots, events, team stats, formation
            s = sh_by.get(om)
            e_ = ev_by.get(om)
            if s is not None and len(s):   # Opta lists the shoot-out kicks last: they are not shots of the match
                k = len(s)
                while k > 0 and s.situation.iloc[k - 1] == "Penalty" and s.minute.iloc[k - 1] >= 119:
                    k -= 1
                kicks = s.iloc[k:]
                cup = ctx.get("comp") == "UCL"
                if went == "PEN" or (went is None and cup and len(kicks) >= 3):
                    if went is None and cup and len(kicks) >= 3:
                        hp = int(kicks[(kicks.team_id.map(tmap) == home) & (kicks.type_id == 16)].shape[0])
                        ap = int(kicks[(kicks.team_id.map(tmap) == away) & (kicks.type_id == 16)].shape[0])
                        con.execute("UPDATE matches SET went_to='PEN', home_pens=COALESCE(home_pens, ?), away_pens=COALESCE(away_pens, ?) WHERE match_id=?", (hp, ap, mid))
                        went = "PEN"
                        self.stats["penalty shoot-outs found"] += 1
                    s = s.iloc[:k]
            if went is None and ctx.get("comp") == "UCL" and \
                    max([*(s.minute.tolist() if s is not None else []), *(e_.minute.tolist() if e_ is not None else []), 0]) >= 108:
                con.execute("UPDATE matches SET went_to='ET' WHERE match_id=? AND went_to IS NULL", (mid,))
                went = "ET"
                self.stats["extra time found"] += 1
                # Opta rows written before extra time was known get their periods again
                con.execute("DELETE FROM match_events WHERE match_id=? AND source=?", (mid, OPTA_SRC))
                con.execute("DELETE FROM shots WHERE match_id=? AND source=?", (mid, OPTA_SRC))
            if s is not None and len(s):
                per = shot_periods(s, (hth + hta) if hth is not None else None, went in ("ET", "PEN"))
                s = s.assign(period=per)
            self.fill_subs_minutes(mid, ev_by.get(om), omap, went)
            self.fill_player_shots(mid, s, omap, gk_rows, tmap, home, away)
            self.fill_shots(mid, s, omap, tmap)
            self.fill_events(mid, ev_by.get(om), s, omap, tmap, home, away, hs, as_, hth, hta, went)
            self.fill_team(mid, ps[ps.match_id == om], s, tmap, home, away)
            self.fill_sheet(mid, ps[ps.match_id == om], tmap, home, away)
        self.tidy_names(people)
        for p in list(self.maybe_orphans):   # players left with no rows at all after removing duplicate line-up rows
            if not any(con.execute(f"SELECT 1 FROM {t} WHERE {c}=? LIMIT 1", (p,)).fetchone() for t, c in
                       (("player_match_stats", "player_id"), ("match_events", "player_id"), ("match_events", "related_player_id"),
                        ("shots", "player_id"))):
                con.execute("DELETE FROM squad_memberships WHERE player_id=?", (p,))
                con.execute("DELETE FROM players WHERE player_id=?", (p,))
                self.reg.pname.pop(p, None)
                self.stats["duplicate players removed"] += 1
            self.maybe_orphans.discard(p)
        return self.stats

    # ------------------------------------------------------------------ row writers
    @staticmethod
    def row_pos(r, usual, d):
        p = detail_pos(r.get("position"), r.get("position_side"))
        if p is None:
            p = usual.get(r["player_id"]) or d.get("position")
        return "GK" if p == "GK" or d.get("position") == "GK" else p

    def opta_values(self, r, pos):
        vals = {}
        if (r["mins"] or 0) <= 0:
            return vals
        fills = dict(OPTA_FILL, **OPTA_EXTRA, **(OPTA_GK_FILL if pos == "GK" else {}))
        for col, fn in fills.items():
            try:
                v = num(fn(r))
            except (KeyError, TypeError):
                v = None
            if v is not None:
                vals[col] = v
        for won, tot in (("tackles_won", "tackles_total"), ("dribbles_succeeded", "dribbles_attempted"), ("crosses_accurate", "crosses_total"),
                         ("passes_accurate", "passes_total"), ("long_balls_accurate", "long_balls_total")):
            if won in vals and tot in vals and vals[tot] < vals[won]:
                vals[tot] = vals[won]
        return vals

    def update_row(self, mid, pid, d, r, usual):
        pos = self.row_pos(r, usual, d)
        new = {}
        if d.get("shirt_number") is None and num(r.get("shirt_number")) is not None:
            new["shirt_number"] = int(num(r["shirt_number"]))
        if d.get("position") is None:
            p = detail_pos(r.get("position"), r.get("position_side")) or usual.get(r["player_id"])
            if p:
                new["position"] = p
        if d.get("is_starter") is None and r.get("is_starter") is not None:
            new["is_starter"] = int(bool(r["is_starter"]))
        if isinstance(r.get("captain"), str) and r["captain"].strip() and not d.get("is_captain"):
            new["is_captain"] = 1
        if (d.get("minutes_played") or 0) != (r["mins"] or 0) and (r["mins"] or 0) > 0 and d.get("touches") is None and d.get("passes_total") is None \
                and "lineups feed" in (d.get("source") or ""):
            # a line-up-only row (no minutes, no stats) for a player Opta shows on the pitch
            new["minutes_played"] = d["minutes_played"] = int(r["mins"])
            self.stats["minutes added to line-up rows"] += 1
        if d.get("shots_total") == 0 and ((d.get("xg") or 0) > 0 or (d.get("shots_on_target") or 0) > 0):
            d["shots_total"] = None   # stored as 0 by a source that left the stat out
        if (d.get("minutes_played") or 0) > 0:
            for col, v in self.opta_values(r, pos).items():
                if col not in d:
                    continue
                if d[col] is None:
                    new[col] = v
                else:
                    self.agree[col] += int(d[col] == v)
                    self.agree[col + "#"] += 1
        if new:
            new["source"] = (d.get("source") or "") + ("" if "opta" in (d.get("source") or "") else "+opta")
            self.con.execute(f"UPDATE player_match_stats SET {', '.join(c + '=?' for c in new)} WHERE match_id=? AND player_id=?",
                             list(new.values()) + [mid, pid])
            self.stats["cells filled in existing player rows"] += len(new) - 1

    def insert_row(self, mid, pid, tid, r, usual):
        pos = self.row_pos(r, usual, {})
        row = dict(match_id=mid, player_id=pid, team_id=tid, is_starter=int(bool(r.get("is_starter"))),
                   is_captain=int(isinstance(r.get("captain"), str) and bool(r["captain"].strip())),
                   shirt_number=int(num(r["shirt_number"])) if num(r.get("shirt_number")) is not None else None,
                   position=detail_pos(r.get("position"), r.get("position_side")) or usual.get(r["player_id"]) or POS_SUB.get(r.get("sub_position")),
                   minutes_played=int(r["mins"] or 0), source=OPTA_SRC)
        if (r["mins"] or 0) > 0:
            row.update(self.opta_values(r, pos))
            if (row.get("shots_on_target") or 0) == 0:
                row["xgot"] = 0
        row = {k: v for k, v in row.items() if k in self.pcols}
        self.con.execute(f"INSERT INTO player_match_stats ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        self.stats["player rows added"] += 1

    def fix_goals(self, mid, home, away, hs, as_, orow_of):
        """Player goals that do not add up to the score are replaced by Opta's when Opta's do."""
        def sums(rows):
            h = sum((g or 0) for t, g, og in rows if t == home) + sum((og or 0) for t, g, og in rows if t == away)
            a = sum((g or 0) for t, g, og in rows if t == away) + sum((og or 0) for t, g, og in rows if t == home)
            return h, a
        rows = self.con.execute("SELECT team_id, goals, own_goals FROM player_match_stats WHERE match_id=?", (mid,)).fetchall()
        if sums(rows) == (hs, as_) or not orow_of:
            return
        new = {p: (int(num(r.get("goals")) or 0), int(num(r.get("ownGoals")) or 0)) for p, r in orow_of.items()}
        cur = {p: (t, g, og) for p, t, g, og in self.con.execute("SELECT player_id, team_id, goals, own_goals FROM player_match_stats WHERE match_id=?", (mid,))}
        trial = [(t, new[p][0], new[p][1]) if p in new else (t, g, og) for p, (t, g, og) in cur.items()]
        if sums(trial) == (hs, as_):
            for p, (g, og) in new.items():
                if (cur[p][1] or 0, cur[p][2] or 0) != (g, og):
                    self.con.execute("UPDATE player_match_stats SET goals=?, own_goals=? WHERE match_id=? AND player_id=?", (g, og, mid, p))
            self.stats["matches with player goals corrected to the score"] += 1

    def fill_subs_minutes(self, mid, ev, omap, went):
        if ev is None:
            return
        for e in ev[ev.event_type == "substitution"].itertuples():
            m = int(e.minute) + 1
            on, off = omap.get(e.player_on_id), omap.get(e.player_off_id)
            if on is not None:
                self.con.execute("UPDATE player_match_stats SET sub_on_minute=? WHERE match_id=? AND player_id=? AND sub_on_minute IS NULL AND COALESCE(is_starter,0)=0 AND minutes_played>0", (m, mid, on))
            if off is not None:
                self.con.execute("UPDATE player_match_stats SET sub_off_minute=? WHERE match_id=? AND player_id=? AND sub_off_minute IS NULL AND minutes_played>0", (m, mid, off))

    def fill_player_shots(self, mid, s, omap, gk_rows, tmap, home, away):
        """xG, npxG and xGOT per player from Opta's shots (only where empty); xGOT faced for goalkeepers."""
        if s is None or not len(s):
            return
        s = s[~s.is_own_goal.fillna(False).astype(bool)]
        for op, g in s.groupby("player_id"):
            pid = omap.get(op)
            if pid is None:
                continue
            xg = round(float(g.xg.fillna(0).sum()), 4)
            npxg = round(float(g[g.situation != "Penalty"].xg.fillna(0).sum()), 4)
            on = g[g.type_id.isin([15, 16]) & ~g.is_blocked.fillna(False).astype(bool)]
            xgot = round(float(on.xgot.fillna(0).sum()), 4)
            self.con.execute("""UPDATE player_match_stats SET xg=COALESCE(xg, ?), npxg=COALESCE(npxg, ?), xgot=CASE WHEN xgot IS NULL OR (xgot=0 AND ?>0) THEN ? ELSE xgot END
                                WHERE match_id=? AND player_id=?""", (xg, npxg, xgot, xgot, mid, pid))
        self.con.execute("""UPDATE player_match_stats SET xg=COALESCE(xg, 0), npxg=COALESCE(npxg, 0) WHERE match_id=? AND minutes_played>0
                            AND (xg IS NULL OR npxg IS NULL) AND source LIKE '%opta%'""", (mid,))
        self.con.execute("""UPDATE player_match_stats SET xgot=0 WHERE match_id=? AND minutes_played>0 AND xgot IS NULL
                            AND shots_on_target=0 AND source LIKE '%opta%'""", (mid,))
        for pid, (tid, r) in gk_rows.items():
            d = self.con.execute("SELECT sub_on_minute, sub_off_minute, goals_conceded, xgot_faced FROM player_match_stats WHERE match_id=? AND player_id=?", (mid, pid)).fetchone()
            if d is None or d[3] is not None:
                continue
            lo, hi = d[0] or 0, d[1] or 200
            opp = s[(s.team_id.map(tmap) != tid) & s.type_id.isin([15, 16]) & ~s.is_blocked.fillna(False).astype(bool)]
            dm = opp.minute + 1
            opp = opp[(dm >= lo) & (dm <= hi)]
            xf = round(float(opp.xgot.fillna(0).sum()), 4)
            goals = int(opp.is_goal.fillna(False).astype(bool).sum())
            self.con.execute("UPDATE player_match_stats SET xgot_faced=?, goals_prevented=? WHERE match_id=? AND player_id=?", (xf, round(xf - goals, 4), mid, pid))

    def fill_shots(self, mid, s, omap, tmap):
        if s is None or not len(s) or self.con.execute("SELECT 1 FROM shots WHERE match_id=? LIMIT 1", (mid,)).fetchone():
            return
        for r in s.itertuples():
            if bool(r.is_own_goal) or tmap.get(r.team_id) is None:
                continue
            minute, added = disp(r.minute, r.period)
            typ = int(r.type_id) if pd.notna(r.type_id) else None
            out = "blocked" if typ == 15 and bool(r.is_blocked) else OPTA_SHOT_OUT.get(typ)
            on_target = out in ("goal", "saved")
            self.con.execute("""INSERT INTO shots (match_id, team_id, player_id, minute, added_time, period, x, y, xg, xgot, outcome, body_part,
                                situation, is_own_goal, goal_mouth_y, goal_mouth_z, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (mid, tmap[r.team_id], omap.get(r.player_id), minute, added, r.period,
                              round(r.x * 1.05, 1) if pd.notna(r.x) else None, round((100 - r.y) * 0.68, 1) if pd.notna(r.y) else None,
                              num(r.xg), num(r.xgot) if on_target else None, out, OPTA_SHOT_BODY.get(r.body_part, "other"),
                              OPTA_SHOT_SIT.get(r.situation, "open_play"), 0, num(r.goalmouth_y), num(r.goalmouth_z), OPTA_SRC))
            self.stats["shots added"] += 1

    def fill_events(self, mid, ev, s, omap, tmap, home, away, hs, as_, hth, hta, went):
        if ev is None or not len(ev):
            return
        have = {r[0] for r in self.con.execute("SELECT DISTINCT event_type FROM match_events WHERE match_id=?", (mid,))}
        groups = {"goals": {"goal", "penalty_goal", "own_goal"}, "cards": {"yellow_card", "second_yellow", "red_card"}, "subs": {"substitution"}}
        out = []
        # goals: period from the matching shot (event order), own goals credited to the other team
        g = ev[ev.event_type == "goal"]
        if not (have & groups["goals"]) and len(g):
            shots = s if s is not None else pd.DataFrame(columns=["player_id", "minute", "second", "period", "is_own_goal", "situation", "eid", "is_goal"])
            gs = shots[shots.is_goal.fillna(False).astype(bool)] if len(shots) else shots
            rows = []
            for e in g.itertuples():
                cand = gs[(gs.minute == e.minute) & (gs.second == e.second)]
                c = cand[cand.player_id == e.player_id] if len(cand) else cand
                c = c if len(c) else cand
                per = c.period.iloc[0] if len(c) else ("1H" if e.minute < 45 else "2H" if e.minute < 90 or went not in ("ET", "PEN") else "ET")
                eid = c.eid.iloc[0] if len(c) else None
                og = bool(c.is_own_goal.iloc[0]) if len(c) else False
                pen = len(c) and c.situation.iloc[0] == "Penalty"
                scorer_team = tmap.get(e.team_id)
                pid = omap.get(e.player_id)
                if not og and pid is not None:   # the scorer's own team decides whether Opta lists a goal under the other side
                    pt = self.con.execute("SELECT team_id FROM player_match_stats WHERE match_id=? AND player_id=?", (mid, pid)).fetchone()
                    if pt and scorer_team is not None and pt[0] != scorer_team:
                        og = True
                rows.append(dict(e=e, per=per, eid=eid, og=og, pen=bool(pen), team=scorer_team, pid=pid))
            order = {"1H": 0, "2H": 1, "ET": 2}
            rows.sort(key=lambda x: (order[x["per"]], x["e"].minute, x["e"].second))
            h = a = 0
            for x in rows:
                e = x["e"]
                team = x["team"]
                if x["og"]:   # credited to the other side
                    pt = self.con.execute("SELECT team_id FROM player_match_stats WHERE match_id=? AND player_id=?", (mid, x["pid"])).fetchone() if x["pid"] else None
                    team = (away if pt[0] == home else home) if pt else team
                if team == home:
                    h += 1
                elif team == away:
                    a += 1
                minute, added = disp(e.minute, x["per"])
                out.append((mid, team, minute, added, x["per"], "own_goal" if x["og"] else "penalty_goal" if x["pen"] else "goal", x["pid"],
                            None if x["og"] else omap.get(e.assist_player_id) if isinstance(e.assist_player_id, str) and e.assist_player_id else None,
                            None, h, a, OPTA_SRC))
            if (h, a) != (hs, as_):
                self.stats["goal timelines not matching the score (skipped)"] += 1
                out = []
        if not (have & groups["cards"]):
            for e in ev[ev.event_type.isin(["yellow_card", "second_yellow", "red_card"])].itertuples():
                per = "1H" if e.minute < 45 else "2H" if e.minute < 90 or went not in ("ET", "PEN") or e.minute < 96 else "ET"
                minute, added = disp(e.minute, per)
                out.append((mid, tmap.get(e.team_id), minute, added, per, e.event_type, omap.get(e.player_id), None, None, None, None, OPTA_SRC))
        if not (have & groups["subs"]):
            for e in ev[ev.event_type == "substitution"].itertuples():
                per = "1H" if e.minute < 45 else "2H" if e.minute < 90 or went not in ("ET", "PEN") or e.minute < 96 else "ET"
                minute, added = disp(e.minute, per)
                out.append((mid, tmap.get(e.team_id), minute, added, per, "substitution", omap.get(e.player_on_id), omap.get(e.player_off_id),
                            None, None, None, OPTA_SRC))
        for row in out:
            self.con.execute("""INSERT INTO match_events (match_id, team_id, minute, added_time, period, event_type, player_id, related_player_id, detail,
                                home_score_after, away_score_after, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", row)
        self.stats["events added"] += len(out)

    def fill_team(self, mid, p, s, tmap, home, away):
        p = p[p.minsPlayed > 0]
        if not len(p):
            return
        tot = {}
        for ot, g in p.groupby("team_id"):
            tid = tmap.get(ot)
            if tid not in (home, away):
                continue
            v = {col: int(g[src].sum()) for col, src in TEAM_SUM.items() if src in g}
            v["yellow_cards"] = int((g.yellowCard + g.secondYellow).sum())
            v["red_cards"] = int(g.redCard.sum())
            v["big_chances"] = int((g.bigChanceScored + g.bigChanceMissed).sum())
            v["ground_duels_won"] = int((g.duelWon - g.aerialWon).sum())
            v["ground_duels_total"] = int((g.duelWon + g.duelLost - g.aerialWon - g.aerialLost).sum())
            v["aerial_duels_total"] = int((g.aerialWon + g.aerialLost).sum())
            v["passes_opp_half"] = int((g.accuratePass - g.accurateBackZonePass).sum())
            tot[tid] = v
        if len(tot) == 2:
            pt = {t: v["passes_total"] for t, v in tot.items()}
            for t in tot:
                if sum(pt.values()):
                    tot[t]["possession_pct"] = round(100.0 * pt[t] / sum(pt.values()), 1)
        if s is not None and len(s):
            s2 = s[~s.is_own_goal.fillna(False).astype(bool)]
            for ot, g in s2.groupby("team_id"):
                tid = tmap.get(ot)
                if tid not in tot:
                    continue
                on = g[g.type_id.isin([15, 16]) & ~g.is_blocked.fillna(False).astype(bool)]
                tot[tid].update(xg=round(float(g.xg.sum()), 2), npxg=round(float(g[g.situation != "Penalty"].xg.sum()), 2),
                                xgot=round(float(on.xgot.sum()), 2), xg_open_play=round(float(g[g.situation == "OpenPlay"].xg.sum()), 2),
                                xg_set_play=round(float(g[g.situation.isin(["Corner", "SetPiece"])].xg.sum()), 2))
            for tid in tot:
                tot[tid].setdefault("xg", 0.0)
        self.unswap_team_rows(mid, tot, home, away)
        for tid, v in tot.items():
            cur = self.con.execute("SELECT * FROM team_match_stats WHERE match_id=? AND team_id=? AND period='ALL'", (mid, tid))
            cols = [c[0] for c in cur.description]
            row = cur.fetchone()
            if row is None:
                r = {k: x for k, x in v.items() if k in self.tcols}
                r.update(match_id=mid, team_id=tid, period="ALL", source=OPTA_SRC)
                self.con.execute(f"INSERT INTO team_match_stats ({','.join(r)}) VALUES ({','.join('?' * len(r))})", list(r.values()))
                self.stats["team rows added"] += 1
                continue
            d = dict(zip(cols, row))
            new = {k: x for k, x in v.items() if k in d and d[k] is None}
            for k, x in v.items():
                if k in d and d[k] is not None and k in ("total_shots", "shots_on_target", "corners", "fouls", "yellow_cards", "passes_total", "xg"):
                    self.agree["team " + k] += int(abs(d[k] - x) <= (0.05 if k == "xg" else 0))
                    self.agree["team " + k + "#"] += 1
            if new:
                new["source"] = (d.get("source") or "") + ("" if "opta" in (d.get("source") or "") else "+" + OPTA_SRC)
                self.con.execute(f"UPDATE team_match_stats SET {', '.join(c + '=?' for c in new)} WHERE match_id=? AND team_id=? AND period='ALL'",
                                 list(new.values()) + [mid, tid])
                self.stats["cells filled in team rows"] += len(new) - 1

    def unswap_team_rows(self, mid, tot, home, away):
        """Team rows stored under the wrong team (the two sides swapped) are put back, judged on five counts against
        Opta's player totals."""
        if len(tot) != 2:
            return
        keys = ("total_shots", "shots_on_target", "passes_total", "fouls", "corners")
        rows = {}
        for tid in (home, away):
            r = self.con.execute(f"SELECT {','.join(keys)} FROM team_match_stats WHERE match_id=? AND team_id=? AND period='ALL'", (mid, tid)).fetchone()
            if r is None:
                return
            rows[tid] = r
        score = lambda r, t: sum(int(r[i] is not None and r[i] == tot[t].get(k)) for i, k in enumerate(keys))
        same = score(rows[home], home) + score(rows[away], away)
        swap = score(rows[home], away) + score(rows[away], home)
        if swap >= 4 and swap >= same + 3:
            full = {}
            for tid in (home, away):
                cur = self.con.execute("SELECT * FROM team_match_stats WHERE match_id=? AND team_id=? AND period='ALL'", (mid, tid))
                full[tid] = dict(zip([c[0] for c in cur.description], cur.fetchone()))
            self.con.execute("DELETE FROM team_match_stats WHERE match_id=? AND period='ALL'", (mid,))
            for tid, other in ((home, away), (away, home)):
                r = dict(full[tid], team_id=other)
                self.con.execute(f"INSERT INTO team_match_stats ({','.join(r)}) VALUES ({','.join('?' * len(r))})", list(r.values()))
            self.stats["swapped team rows put back"] += 1

    def fill_sheet(self, mid, p, tmap, home, away):
        if "team_formation" not in p:
            return
        for ot, f in p.dropna(subset=["team_formation"]).groupby("team_id").team_formation.first().items():
            tid = tmap.get(ot)
            f = re.sub(r"\D", "", str(f))
            if tid not in (home, away) or not f:
                continue
            if not self.con.execute("SELECT 1 FROM match_team_sheets WHERE match_id=? AND team_id=?", (mid, tid)).fetchone():
                self.con.execute("INSERT INTO match_team_sheets (match_id, team_id, is_home, formation, source) VALUES (?,?,?,?,?)",
                                 (mid, tid, int(tid == home), "-".join(f), OPTA_SRC))
                self.stats["formations added"] += 1
            else:
                self.con.execute("UPDATE match_team_sheets SET formation=? WHERE match_id=? AND team_id=? AND formation IS NULL", ("-".join(f), mid, tid))


def write_standings(con, sid, comp_key):
    """League table after every matchday (league, or Champions League league phase) from the results in the database."""
    rule = COMPS[comp_key]["rule"]
    con.execute("DELETE FROM standings WHERE season_id=?", (sid,))
    ms = con.execute("""SELECT m.round_no, m.home_team_id, m.away_team_id, m.home_score, m.away_score, hs.xg, as_.xg
                        FROM matches m
                        LEFT JOIN team_match_stats hs ON hs.match_id=m.match_id AND hs.team_id=m.home_team_id AND hs.period='ALL'
                        LEFT JOIN team_match_stats as_ ON as_.match_id=m.match_id AND as_.team_id=m.away_team_id AND as_.period='ALL'
                        WHERE m.season_id=? AND m.home_score IS NOT NULL AND m.round_no IS NOT NULL
                          AND (m.stage IS NULL OR m.stage IN ('League phase','Group stage'))
                        ORDER BY m.kickoff_utc""", (sid,)).fetchall()
    teams = sorted({r[0] for r in con.execute("""SELECT home_team_id FROM matches WHERE season_id=? AND (stage IS NULL OR stage IN ('League phase','Group stage'))
                                                UNION SELECT away_team_id FROM matches WHERE season_id=? AND (stage IS NULL OR stage IN ('League phase','Group stage'))""", (sid, sid))})
    if not ms or not teams:
        return 0
    xg_complete = all(r[5] is not None and r[6] is not None for r in ms)
    n = 0
    for rnd in range(1, max(m[0] for m in ms) + 1):
        played = [m[1:7] for m in ms if m[0] <= rnd]
        order, tab, pts = rank(teams, played, rule)
        for pos, t in enumerate(order, 1):
            x = tab[t]
            con.execute("""INSERT INTO standings (season_id, after_round, group_name, team_id, position, played, won, drawn, lost,
                           goals_for, goals_against, goal_diff, points, form, xg_for, xg_against) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (sid, rnd, None, t, pos, x["p"], x["w"], x["d"], x["l"], x["gf"], x["ga"], x["gf"] - x["ga"], pts(t),
                         "".join(x["res"][-5:]), round(x["xf"], 2) if xg_complete else None, round(x["xa"], 2) if xg_complete else None))
            n += 1
    return n


def standings_xg(con, sid):
    """xG for / against in existing tables (positions untouched), once every counted match has team xG."""
    q = """SELECT COUNT(*), SUM(h.xg IS NOT NULL AND a.xg IS NOT NULL) FROM matches m
           LEFT JOIN team_match_stats h ON h.match_id=m.match_id AND h.team_id=m.home_team_id AND h.period='ALL'
           LEFT JOIN team_match_stats a ON a.match_id=m.match_id AND a.team_id=m.away_team_id AND a.period='ALL'
           WHERE m.season_id=? AND m.home_score IS NOT NULL AND m.round_no IS NOT NULL AND (m.stage IS NULL OR m.stage IN ('League phase','Group stage'))"""
    n, with_xg = con.execute(q, (sid,)).fetchone()
    if not n or n != with_xg:
        return 0
    cur = con.execute("""UPDATE standings SET
        xg_for = (SELECT ROUND(SUM(t.xg), 2) FROM matches m JOIN team_match_stats t ON t.match_id=m.match_id AND t.team_id=standings.team_id AND t.period='ALL'
                  WHERE m.season_id=standings.season_id AND m.round_no <= standings.after_round AND m.home_score IS NOT NULL
                    AND (m.stage IS NULL OR m.stage IN ('League phase','Group stage'))),
        xg_against = (SELECT ROUND(SUM(o.xg), 2) FROM matches m JOIN team_match_stats o ON o.match_id=m.match_id AND o.team_id!=standings.team_id AND o.period='ALL'
                  WHERE m.season_id=standings.season_id AND m.round_no <= standings.after_round AND m.home_score IS NOT NULL
                    AND standings.team_id IN (m.home_team_id, m.away_team_id) AND (m.stage IS NULL OR m.stage IN ('League phase','Group stage')))
        WHERE season_id=? AND xg_for IS NULL""", (sid,))
    return cur.rowcount


def write_squads(con, sid):
    """Squad lists (who played for whom in a season) from the player rows."""
    con.execute("DELETE FROM squad_memberships WHERE season_id=?", (sid,))
    con.execute("""INSERT INTO squad_memberships (season_id, team_id, player_id, shirt_number, first_match_date, last_match_date)
                   SELECT m.season_id, p.team_id, p.player_id,
                          (SELECT shirt_number FROM player_match_stats x JOIN matches mm USING(match_id)
                           WHERE x.player_id=p.player_id AND x.team_id=p.team_id AND mm.season_id=m.season_id AND shirt_number IS NOT NULL
                           GROUP BY shirt_number ORDER BY COUNT(*) DESC LIMIT 1),
                          MIN(DATE(m.kickoff_utc)), MAX(DATE(m.kickoff_utc))
                   FROM player_match_stats p JOIN matches m USING (match_id) WHERE m.season_id = ?
                   GROUP BY p.team_id, p.player_id""", (sid,))


def opta_download(fx):
    """Local paths of the five Opta files (downloaded at most every 6 hours), or None without pyarrow / network."""
    try:
        import pyarrow.dataset  # noqa: F401
    except ImportError:
        log.warning("  Opta detail skipped: install pyarrow (pip install pyarrow)")
        return None
    paths = {}
    for name in OPTA_FILES:
        p = fx.download(f"{OPTA_REL}/{name}.parquet")
        if p is None:
            log.warning("  Opta file %s not available: Opta detail skipped", name)
            return None
        paths[name] = p
    return paths


def opta_fill_season(con, of, comp_key, season_name, paths, add_results=False, create=False):
    """Run the Opta fill on one competition-season already in the database (create=True: add the season from Opta's
    fixture list when the database does not have it). Returns the counts of what was added."""
    y = int(season_name[:4])
    frames = read_opta(paths, OPTA_COMP[comp_key], f"{y}-{y + 1}")
    cfg = COMPS[comp_key]
    had = of.season_id(cfg["cid"], season_name) is not None
    ctx = of.load(comp_key, season_name, frames, cfg["cid"], create=create, country=cfg["country"] if comp_key != "UCL" else None,
                  add_fixtures=add_results)
    if ctx is None:
        return None
    of.link(ctx, frames)
    of.settle_links()
    merged = of.stats.pop("duplicate players merged", 0)
    fixtures = of.stats.pop("fixtures added", 0)
    of.stats.clear()
    of.agree.clear()
    of.fill(ctx, frames, add_results=add_results)
    if fixtures:
        of.stats["fixtures added"] = fixtures
    sid = ctx["sid"]
    groups = con.execute("SELECT COUNT(*) FROM standings WHERE season_id=? AND group_name IS NOT NULL", (sid,)).fetchone()[0]
    tables = con.execute("SELECT COUNT(*) FROM standings WHERE season_id=?", (sid,)).fetchone()[0]
    if not groups and (tables or not had):   # tables again, now with xG
        write_standings(con, sid, comp_key)
    write_squads(con, sid)
    out = dict(of.stats)
    if merged:
        out["duplicate players merged"] = merged
    return out


# =============================================================================
# Checks + report
# =============================================================================
def check_season(sd):
    issues = []
    fin = [k for k, m in sd.matches.items() if m.get("home_score") is not None]
    with_players = {k for (k, p), d in sd.pms.items() if (d.get("minutes_played") or 0) > 0}
    bad = 0
    for k in with_players & set(fin):
        m = sd.matches[k]
        hg = sum((d.get("goals") or 0) for (kk, p), d in sd.pms.items() if kk == k and d["team_id"] == m["home"]) + \
             sum((d.get("own_goals") or 0) for (kk, p), d in sd.pms.items() if kk == k and d["team_id"] == m["away"])
        ag = sum((d.get("goals") or 0) for (kk, p), d in sd.pms.items() if kk == k and d["team_id"] == m["away"]) + \
             sum((d.get("own_goals") or 0) for (kk, p), d in sd.pms.items() if kk == k and d["team_id"] == m["home"])
        both_sides = all(any(d["team_id"] == t for (kk, p), d in sd.pms.items() if kk == k) for t in (m["home"], m["away"]))
        if both_sides and (hg, ag) != (m["home_score"], m["away_score"]):
            bad += 1
    if bad:
        issues.append(f"{bad} matches where player goals do not add up to the score")
    return issues


def main():
    ap = argparse.ArgumentParser(description="Weekly update of football.db (current season)")
    ap.add_argument("--db", default=str(Path(__file__).resolve().parent / "football.db"),
                    help="path to football.db (default: football.db next to this script)")
    ap.add_argument("--cache", default=None, help="download cache folder (default: 'cache' next to the database)")
    ap.add_argument("--season", type=int, default=None, help="season start year (default: current season)")
    ap.add_argument("--competitions", default="PL,LALIGA,SERIEA,UCL", help="comma list of PL, LALIGA, SERIEA, UCL")
    ap.add_argument("--fdorg-key", default=os.environ.get("FOOTBALL_DATA_ORG_KEY"), help="free football-data.org API key (Champions League results)")
    ap.add_argument("--fd-csv-dir", default=None, help="folder with football-data.co.uk CSVs (E0.csv, SP1.csv, I1.csv) to use instead of downloading")
    ap.add_argument("--dry-run", action="store_true", help="build and check everything but leave the database unchanged")
    ap.add_argument("--force", action="store_true", help="allow replacing a past season or a season with fewer finished matches")
    ap.add_argument("--keep-backups", type=int, default=6)
    ap.add_argument("--offline", action="store_true", help="use only the cache, no network")
    ap.add_argument("--no-opta", action="store_true", help="skip the Opta files (about 600 MB a week; needs pyarrow)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    try:   # Windows consoles: never crash on a club name with accents
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    db_path = Path(args.db).expanduser().resolve()
    home = db_path.parent          # cache, logs and backups live next to the database (safe for scheduled runs)
    args.cache = args.cache or str(home / "cache")
    logdir = home / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(logdir / f"update_{stamp}.log", encoding="utf-8")])
    if not db_path.exists():
        log.error("Database not found: %s", db_path)
        return 2
    year = args.season or current_season()
    season_name = f"{year}/{str(year + 1)[2:]}"
    if args.season and args.season != current_season() and not args.force:
        log.error("Season %s is not the current season. Past seasons were built with richer historical sources and "
                  "would lose data if replaced. Use --force only on a copy.", season_name)
        return 2
    log.info("football.db updater %s · season %s · %s", VERSION, season_name, "DRY RUN" if args.dry_run else "live")

    work = db_path.with_name(db_path.stem + ".updating.db")
    shutil.copy2(db_path, work)
    con = sqlite3.connect(work)
    con.execute("PRAGMA foreign_keys = ON")
    fx = Fetcher(args.cache, offline=args.offline)
    report = {}
    opta_paths, of = None, None
    try:
        migrate(con)
        reg = Registry(con)
        for ck in [c.strip().upper() for c in args.competitions.split(",") if c.strip()]:
            if ck not in COMPS:
                log.warning("Unknown competition %s (use PL, LALIGA, SERIEA, UCL)", ck)
                continue
            cfg = COMPS[ck]
            log.info("== %s %s", cfg["name"], season_name)
            sd = SeasonData(ck, season_name)
            try:
                if ck == "UCL":
                    build_ucl(sd, reg, fx, year, args)
                else:
                    teams = build_league(ck, sd, reg, fx, year, args)
                    if ck == "PL" and teams:
                        build_pl_detail(sd, reg, fx, year, teams)
                        opta = None if args.no_opta else load_opta(fx, ck, year)
                        if opta:
                            apply_opta(sd, reg, opta, teams)
                        team_physical_from_players(sd)
                    ht_from_timeline(sd)
            except Exception as e:  # noqa: BLE001
                log.exception("  %s failed: %s (left unchanged)", cfg["name"], e)
                report[cfg["name"]] = dict(status="failed", error=str(e))
                continue
            old = con.execute("""SELECT COUNT(*) FROM matches m JOIN seasons s USING(season_id)
                                 WHERE s.competition_id=? AND s.name=? AND m.home_score IS NOT NULL""", (cfg["cid"], season_name)).fetchone()[0]
            new = sd.finished()
            for n in sd.notes:
                log.info("  %s", n)
            issues = check_season(sd)
            for i in issues:
                log.warning("  check: %s", i)
            if not sd.matches:
                report[cfg["name"]] = dict(status="skipped", reason="; ".join(sd.notes))
                continue
            old_rows, old_shots = con.execute("""SELECT (SELECT COUNT(*) FROM player_match_stats p JOIN matches m USING(match_id) JOIN seasons s USING(season_id)
                                                          WHERE s.competition_id=? AND s.name=? AND p.minutes_played>0 AND COALESCE(p.source,'') != 'opta (pannadata)'),
                                                         (SELECT COUNT(*) FROM shots x JOIN matches m USING(match_id) JOIN seasons s USING(season_id)
                                                          WHERE s.competition_id=? AND s.name=? AND COALESCE(x.source,'') != 'opta (pannadata)')""",
                                              (cfg["cid"], season_name, cfg["cid"], season_name)).fetchone()
            new_rows = sum(1 for d in sd.pms.values() if (d.get("minutes_played") or 0) > 0)
            poorer = new < old or new_rows < 0.95 * old_rows or len(sd.shots) < 0.95 * old_shots
            if poorer and not args.force:   # a source is down or behind: never replace richer data with poorer
                log.warning("  new data is poorer than the database (finished %d vs %d, player rows %d vs %d, shots %d vs %d): "
                            "keeping the database version", new, old, new_rows, old_rows, len(sd.shots), old_shots)
                report[cfg["name"]] = dict(status="kept", finished_before=old, finished_now=new)
            else:
                sid, key2mid = write_season(con, reg, sd, cfg["cid"], season_name)
                latest = max((m["kickoff_utc"] for m in sd.matches.values() if m.get("home_score") is not None and m.get("kickoff_utc")), default=None)
                report[cfg["name"]] = dict(status="updated", matches=len(sd.matches), finished=new, new_results=new - old,
                                           latest_result=latest[:10] if latest else None,
                                           player_rows=sum(1 for d in sd.pms.values() if (d.get("minutes_played") or 0) > 0),
                                           shots=len(sd.shots), events=len(sd.events), checks=issues)
                log.info("  updated: %d matches (%d finished, %+d since last run), %d player rows, %d shots, %d events",
                         len(sd.matches), new, new - old, report[cfg["name"]]["player_rows"], len(sd.shots), len(sd.events))
            if ck in OPTA_DETAIL and not args.no_opta:   # player, team, shot and event detail from Opta
                try:
                    if opta_paths is None:
                        opta_paths = opta_download(fx) or False
                    if opta_paths:
                        of = of or OptaFill(con, reg)
                        added = opta_fill_season(con, of, ck, season_name, opta_paths, add_results=True)
                        if added:
                            report[cfg["name"]]["opta"] = added
                            log.info("  Opta: %s", ", ".join(f"{k} {v}" for k, v in added.items()))
                except Exception as e:  # noqa: BLE001
                    log.exception("  Opta detail failed for %s: %s (results and tables are still updated)", cfg["name"], e)
                    report[cfg["name"]]["opta"] = f"failed: {e}"
        con.commit()
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or con.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("integrity check failed on the updated copy")
        con.close()
    except Exception:
        con.close()
        work.unlink(missing_ok=True)
        log.exception("Update failed; the database was not changed")
        return 1
    log.info("downloads: %s", dict(fx.stats))
    if args.dry_run:
        work.unlink(missing_ok=True)
        log.info("Dry run finished; the database was not changed")
    else:
        bdir = home / "backups"
        bdir.mkdir(exist_ok=True)
        shutil.copy2(db_path, bdir / f"{db_path.stem}_{stamp}.db")
        for old in sorted(bdir.glob(f"{db_path.stem}_*.db"))[:-args.keep_backups]:
            old.unlink()
        try:
            os.replace(work, db_path)
        except PermissionError:
            log.error("Could not replace %s - is it open in another program (e.g. DB Browser)? The updated database was "
                      "left as %s; close the other program and rename it, or simply run the update again.", db_path, work)
            return 1
        log.info("Database updated (backup in %s)", bdir)
    (logdir / f"update_{stamp}.json").write_text(json.dumps(dict(season=season_name, dry_run=args.dry_run, competitions=report), indent=2))
    print(json.dumps(report, indent=2))
    return 0 if all(v.get("status") != "failed" for v in report.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
