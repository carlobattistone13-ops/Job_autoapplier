@echo off
rem Continues after the model ran out of credit: scores what is left, writes letters, opens the report. No new search.
rem Double-click it in File Explorer. Everything it prints is also saved in resume_log.txt.
rem Options, e.g. --limit 20 (score at most 20 jobs) or --no-letters:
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
.venv\Scripts\python.exe -m autoapplier --log resume_log.txt %P% resume %OPTIONS% --open
echo.
echo Finished. The full output is in resume_log.txt
pause
