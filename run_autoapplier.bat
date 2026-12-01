@echo off
rem Searches for new postings, scores them, writes letters and opens the report.
rem Double-click it in File Explorer. Everything it prints is also saved in run_log.txt.
rem Options, e.g. --fit A (only priority-A companies) or --limit 20:
set OPTIONS=
rem With several profiles, the folder name in profiles\, e.g. anna-kowalczyk:
set PROFILE=
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
chcp 65001 >nul
if not exist .venv\Scripts\python.exe (
  echo The .venv folder is missing: install first, see README.md
  pause
  exit /b 1
)
set P=
if defined PROFILE set P=-p %PROFILE%
.venv\Scripts\python.exe -m autoapplier --log run_log.txt %P% run %OPTIONS% --open
echo.
echo Finished. The full output is in run_log.txt
pause
