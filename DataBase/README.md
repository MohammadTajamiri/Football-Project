# football.db weekly updater

`update_db.py` brings `football.db` up to date with the newest matches of the **current season**
(2026/27 now; it moves to the next season by itself every July). Run it once a week, or whenever you like.
It never touches 2023/24 – 2025/26 (those were filled once with `backfill_opta.py`, see below).

## Setup (once)

1. Put `update_db.py`, `backfill_opta.py`, `run_weekly.sh` / `run_weekly.bat` in the same folder as `football.db`.
2. Install Python 3.9 or newer, then:
   ```
   pip install -r requirements.txt
   ```
3. Try it without changing anything:
   ```
   python update_db.py --dry-run
   ```
   then for real:
   ```
   python update_db.py
   ```
   A run takes 3–6 minutes (plus the weekly Opta download, about 600 MB) and ends with a short report per competition.

### Optional: full Champions League (free key)

Not needed any more for the data itself: the Opta step adds every Champions League match (results, new knockout
fixtures, stats, line-ups, shot maps) and the league-phase table. A free key from football-data.org adds a second,
official fixture list (stage names, kick-off changes, legs) as soon as UEFA publishes it:

1. Register at <https://www.football-data.org/client/register> (free tier, no card).
2. Put the key in the run script (`FOOTBALL_DATA_ORG_KEY=...` line), or pass `--fdorg-key YOURKEY`.

The same key also gives a second source for La Liga and Serie A results.

## Run it every week

Best moment: **Tuesday morning**, after the Monday-night league games. The sources publish within a day.

**Windows (Task Scheduler)** – open a Command Prompt and run (change the path):
```
schtasks /Create /SC WEEKLY /D TUE /ST 07:00 /TN "football-db weekly update" /TR "\"C:\path\to\folder\run_weekly.bat\""
```
To run it now: `schtasks /Run /TN "football-db weekly update"`. If the PC is off at 07:00, open Task Scheduler →
the task → Properties → Settings → tick *Run task as soon as possible after a scheduled start is missed*.

**macOS / Linux (cron)** – `chmod +x run_weekly.sh`, then `crontab -e` and add (change the path):
```
0 7 * * 2  /path/to/folder/run_weekly.sh >> /path/to/folder/logs/cron.log 2>&1
```
On macOS, if cron can't read the folder, give `cron` Full Disk Access (System Settings → Privacy & Security),
or keep the folder outside Desktop/Documents.

## What gets updated

| | Premier League | La Liga, Serie A | Champions League |
|---|---|---|---|
| Fixtures, kick-off times, results | ✓ | ✓ (+ Opta) | ✓ Opta, every match (+ football-data.org with a key) |
| Half-time score, referee, attendance | ✓ half-time from Opta; referee from football-data.co.uk | ✓ (+ Opta) | ✓ Opta |
| Team match stats | ✓ FotMob: xG, xGOT, possession, big chances, passes, duels… + distance / sprints | ✓ Opta: the same ~40 stats (possession from pass share, xG from Opta's shots) | ✓ same, every club (FotMob for English clubs' matches) |
| Player match stats | ✓ FotMob (~50 stats incl. distance, sprints, top speed) + official FPL minutes, starts, goals, assists, cards, own goals + Opta for every stat FotMob leaves empty | ✓ Opta: 45 of the 48 FotMob stats + goalkeeping | ✓ Opta, every club (FotMob for English clubs' players) |
| Line-ups: formation, shirt number, position, captain, substitutes, substitution minutes | ✓ Opta | ✓ Opta | ✓ Opta |
| Goal timeline (scorer, assist, minute, running score) | ✓ checked against the final score | ✓ Opta, checked against the score | ✓ Opta, checked; extra time and shoot-outs detected |
| Cards and substitutions with minutes | ✓ | ✓ Opta | ✓ Opta |
| Shot maps (xG, xGOT) | ✓ FotMob | ✓ Opta | ✓ Opta (FotMob for English clubs' matches) |
| Momentum, FotMob player ratings | ✓ momentum; ratings when FotMob publishes them (not yet for 2026/27) | – | – |
| League table after every matchday (xG for/against) | ✓ | ✓ | ✓ league phase |
| New clubs and players | added automatically | added automatically | added automatically |

Opta data comes from the public pannadata project (github.com/peteowen1/pannadata), which republishes Opta's
match data daily; Opta is the provider behind FotMob's numbers. Needs `pyarrow` (in requirements.txt).
Each Opta player and club is stored once with its Opta id (`players.opta_player_id`, `teams.opta_team_id`), so the
same footballer keeps one player id across the four competitions.

Still empty outside the Premier League: FotMob player ratings, momentum, expected assists (xA) per match, FotMob's
"defensive contributions", and distance / sprint data (published only for the Premier League). xG outside the
Premier League comes from the pannadata model on Opta's shots; Understat's xG is kept where it was already loaded
(La Liga and Serie A shot maps 2023/24 – 2024/25).

New columns appear in the database the first time they are published (`distance_covered`, `walking_distance`,
`running_distance`, `sprinting_distance`, `number_of_sprints`, `top_speed`, `corners`).

## Filling past seasons: `backfill_opta.py` (once)

Your `football.db` has already been filled. Run it again only on another copy of the database, or after a
correction in the Opta files:
```
python backfill_opta.py                      # every season from 2023/24 of the four competitions
python backfill_opta.py --create-current     # also add the current La Liga / Serie A / Champions League season
                                             # from Opta's fixture list if the database does not have it yet
```
It only fills empty cells and adds missing rows, so running it twice changes nothing. It also puts back team
stats stored under the wrong team, corrects player goals that do not add up to the score, and merges players that
were in the database twice (once from Premier League sources, once from La Liga or Serie A sources). Runs on a copy
with a backup in `backups/`; takes about 10 minutes.

## How it stays safe

- It works on a copy (`football.updating.db`) and only swaps it in when everything has been built and checked
  (database integrity, foreign keys). A dated backup of the previous version goes to `backups/` (last 6 kept).
- A competition is only replaced when the new data is at least as complete as what the database already holds
  (finished matches, player rows, shots). If a source is down or a day behind, that competition is kept as it is
  and the report says `"status": "kept"`.
- Goal timelines are written only when they add up to the final score. Player goals are checked against the score.
- Match ids, team ids and player ids stay the same from one run to the next.
- Downloads are cached in `cache/` for 6 hours, so running it twice in a row is quick.

## Options

| Option | |
|---|---|
| `--db PATH` | the database (default: `football.db` next to the script) |
| `--dry-run` | build and check everything, change nothing |
| `--competitions PL,LALIGA,SERIEA,UCL` | update only some competitions |
| `--fdorg-key KEY` | football-data.org key (or set `FOOTBALL_DATA_ORG_KEY`) |
| `--fd-csv-dir DIR` | use football-data.co.uk CSVs you downloaded yourself (`E0.csv`, `SP1.csv`, `I1.csv`) |
| `--offline` | use only the cache |
| `--no-opta` | skip the Opta step (saves the ~600 MB download; La Liga, Serie A and Champions League then get results, basic team stats and tables only) |
| `--keep-backups N` | how many backups to keep (default 6) |
| `--force` | replace even if the new data looks poorer (use on a copy) |
| `-v` | detailed log |

Exit code 0 = fine, 1 = a competition failed (others still updated) or the database was locked, 2 = bad arguments.

## Reading the report

Every run writes `logs/update_<date>.log` and `logs/update_<date>.json`, and prints something like:
```
"Premier League": {"status": "updated", "finished": 100, "new_results": 10, "latest_result": "2026-11-08",
                   "player_rows": 3084, "shots": 2725, "events": 1153, "checks": []}
```
`checks` lists anything that didn't add up. `kept` means a source was behind and nothing was lost; the Opta step
still runs and adds the newest results and stats (`"opta": {...}` in the report).

## Troubleshooting

- **"Could not replace football.db – is it open in another program?"** Close DB Browser / Excel / the viewer
  and run it again.
- **"cannot match club name …"** A source spelled a club in a new way. Add the spelling to `TEAM_ALIAS`
  near the top of `update_db.py` (e.g. `"new spelling": "Name In Database"`) and run again; the other
  competitions were updated anyway.
- **football-data.co.uk unreachable** (some networks block it): download `E0.csv`, `SP1.csv`, `I1.csv` for 2026/27
  from <https://www.football-data.co.uk/data.php> into a folder and pass `--fd-csv-dir that-folder`.
- **A wrong result or stat** usually fixes itself the following week, when the source corrects it: each run
  rebuilds the whole current season.
