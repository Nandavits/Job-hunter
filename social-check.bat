@echo off
rem Social reader: looks through LinkedIn / Instagram posts for job sites (read-only, slow). Run by the
rem "Job Hunter social" scheduled task every 2 hours; you can also double-click it.
cd /d "%~dp0"
set PYTHONUTF8=1
set DATABASE_URL=postgresql+psycopg://jobhunter:jobhunter@127.0.0.1:5433/jobhunter
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
if not exist logs mkdir logs
"%PY%" -m jobhunter social >> logs\social.log 2>&1
