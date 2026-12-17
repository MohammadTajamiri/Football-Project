@echo off
rem Weekly update of football.db (Windows). Used by Task Scheduler; also fine to double-click.
rem Expects football.db in the same folder as this file (edit DB below if it lives elsewhere).
setlocal
set "HERE=%~dp0"
set "DB=%HERE%football.db"
rem set "FOOTBALL_DATA_ORG_KEY=your-free-key"    (optional: full Champions League)
cd /d "%HERE%"
py -3 "%HERE%update_db.py" --db "%DB%"
if errorlevel 9009 python "%HERE%update_db.py" --db "%DB%"
endlocal
