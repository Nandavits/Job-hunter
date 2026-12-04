@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Job Hunter - web app on this laptop only (keep this window open)
rem The Job Hunter web app ONLY on this laptop: http://127.0.0.1:8100
rem No tunnel, no internet address - nobody outside this laptop can open it. Close this window to stop it.
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo The dashboard is not installed yet. Run dashboard.bat once first.
  pause & exit /b 1
)
"%PY%" -c "import httpx" 2>nul || "%PY%" -m pip install -q -r requirements-dashboard.txt
if not exist data\web mkdir data\web
start "" cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:8100/signup"
echo Job Hunter web app: http://127.0.0.1:8100   (only on this laptop)
"%PY%" -m jobhunter webapp --port 8100
pause
