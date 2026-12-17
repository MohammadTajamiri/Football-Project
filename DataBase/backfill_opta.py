#!/usr/bin/env python3
"""
One-off Opta backfill for football.db (run once; the weekly update_db.py keeps the current season filled after that).

For every season of the Premier League, La Liga, Serie A and the Champions League already in the database, it adds
from Opta (pannadata project on GitHub):
  - player match stats for matches that had none, plus every empty stat in existing rows
    (La Liga / Serie A after 3 Feb 2025, all Champions League clubs, Premier League 2024/25 gaps)
  - substitutes' and unused players' line-up rows, shirt numbers, positions, starters, substitution minutes
  - team match stats (possession from pass share, passes, duels, xG from Opta's shots ...), formations
  - shot maps with xG / xGOT for matches without one; goals with assists, cards and substitutions with minutes
  - referees and attendances where Opta has them
It only fills empty cells and adds missing rows; nothing that is already in the database is overwritten, except
  - team rows stored under the wrong team (both sides swapped), which are put back, and
  - player goals that do not add up to the final score, which take Opta's numbers when those do.
Players that Opta shows to be one person (e.g. loaded once from Premier League and once from La Liga sources) are
merged into one player.

    python backfill_opta.py                       # football.db next to this script
    python backfill_opta.py --db "D:/data/football.db"
    python backfill_opta.py --create-current      # also add La Liga / Serie A / Champions League current season
                                                  # from Opta's fixture list when the database does not have it

Runs on a copy of the database and replaces it only after the integrity checks pass (backup in backups/).
Needs: pandas, pyarrow. Downloads about 600 MB once (cache/ next to the database).
"""
import argparse
import json
import logging
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import update_db as U

log = logging.getLogger("update_db")


def main():
    ap = argparse.ArgumentParser(description="Opta backfill for football.db")
    ap.add_argument("--db", default=str(Path(__file__).resolve().parent / "football.db"))
    ap.add_argument("--cache", default=None)
    ap.add_argument("--opta-dir", default=None, help="folder that already holds the five opta_*.parquet files")
    ap.add_argument("--competitions", default="PL,LALIGA,SERIEA,UCL")
    ap.add_argument("--from-season", type=int, default=2023, help="first season start year (default 2023)")
    ap.add_argument("--create-current", action="store_true", help="add the current La Liga / Serie A / Champions League season from Opta if missing")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    db_path = Path(args.db).expanduser().resolve()
    home = db_path.parent
    (home / "logs").mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(home / "logs" / f"backfill_{stamp}.log", encoding="utf-8")])
    if not db_path.exists():
        log.error("Database not found: %s", db_path)
        return 2
    if args.opta_dir:
        paths = {n: Path(args.opta_dir) / f"{n}.parquet" for n in U.OPTA_FILES}
        missing = [str(p) for p in paths.values() if not p.exists()]
        if missing:
            log.error("Missing Opta files: %s", ", ".join(missing))
            return 2
    else:
        paths = U.opta_download(U.Fetcher(args.cache or str(home / "cache")))
        if not paths:
            log.error("Opta files could not be downloaded")
            return 1
    work = db_path.with_name(db_path.stem + ".backfill.db")
    shutil.copy2(db_path, work)
    con = sqlite3.connect(work)
    con.execute("PRAGMA foreign_keys = ON")
    report = {}
    try:
        U.migrate(con)
        reg = U.Registry(con)
        of = U.OptaFill(con, reg)
        cur_year = U.current_season()
        todo = []
        for ck in [c.strip().upper() for c in args.competitions.split(",") if c.strip()]:
            for y in range(args.from_season, cur_year + 1):
                todo.append((ck, f"{y}/{str(y + 1)[2:]}"))
        # pass 1: pair Opta players with the database's players in every season (links and duplicate merges)
        ctxs = []
        for ck, sname in todo:
            y = int(sname[:4])
            frames = U.read_opta(paths, U.OPTA_COMP[ck], f"{y}-{y + 1}")
            cfg = U.COMPS[ck]
            create = args.create_current and y == cur_year and ck in U.OPTA_DETAIL
            had = of.season_id(cfg["cid"], sname) is not None
            ctx = of.load(ck, sname, frames, cfg["cid"], create=create, country=cfg["country"] if ck != "UCL" else None)
            if ctx is None:
                continue
            of.link(ctx, frames)
            ctxs.append((ck, sname, ctx, had))
            log.info("%s %s: %d of %d Opta matches found in the database", cfg["name"], sname, len(ctx["mmap"]), len(frames["opta_fixtures"]))
        of.settle_links()
        merged = of.stats.pop("duplicate players merged", 0)
        log.info("players linked to Opta: %d; duplicate players merged: %d", len(of.opid2pid), merged)
        # pass 2: fill
        for ck, sname, ctx, had in ctxs:
            y = int(sname[:4])
            frames = U.read_opta(paths, U.OPTA_COMP[ck], f"{y}-{y + 1}")
            if ck == "UCL":
                frames["opta_fixtures"] = frames["opta_fixtures"][frames["opta_fixtures"].match_id.isin(ctx["mmap"].keys())]
            of.stats.clear()
            of.fill(ctx, frames, add_results=ck != "PL")
            sid = ctx["sid"]
            groups = con.execute("SELECT COUNT(*) FROM standings WHERE season_id=? AND group_name IS NOT NULL", (sid,)).fetchone()[0]
            if not had and not groups:
                U.write_standings(con, sid, ck)     # a season added from Opta's fixture list
            else:
                U.standings_xg(con, sid)            # existing tables keep their positions; xG columns filled
            U.write_squads(con, sid)
            report[f"{U.COMPS[ck]['name']} {sname}"] = dict(of.stats)
            log.info("%s %s: %s", U.COMPS[ck]["name"], sname, ", ".join(f"{k} {v}" for k, v in of.stats.items()))
        report["duplicate players merged"] = merged
        con.commit()
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or con.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("integrity check failed on the filled copy")
        con.close()
    except Exception:
        con.close()
        work.unlink(missing_ok=True)
        log.exception("Backfill failed; the database was not changed")
        return 1
    if args.dry_run:
        work.unlink(missing_ok=True)
        log.info("Dry run finished; the database was not changed")
    else:
        bdir = home / "backups"
        bdir.mkdir(exist_ok=True)
        shutil.copy2(db_path, bdir / f"{db_path.stem}_before_backfill_{stamp}.db")
        work.replace(db_path)
        log.info("Database filled (backup in %s)", bdir)
    (home / "logs" / f"backfill_{stamp}.json").write_text(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
