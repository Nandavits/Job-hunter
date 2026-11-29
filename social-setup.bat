@echo off
title Job Hunter - social reader setup
cd /d "%~dp0"
set PYTHONUTF8=1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
echo.
echo The social reader looks through LinkedIn and Instagram posts for job sites, every 3 hours.
echo It only reads (never likes, posts, messages or connects) and stops at any security check.
echo LinkedIn and Instagram do not allow automated reading: your accounts may be restricted or banned.
echo.
findstr /r /c:"^social:" config\config.yaml >/dev/null || (
  echo.>> config\config.yaml
  echo social:>> config\config.yaml
  echo   enabled: true>> config\config.yaml
  echo   max_pages_per_run: 3>> config\config.yaml
  echo   scrolls: 4>> config\config.yaml
)
echo Step 1: a Chrome window opens (Job Hunter's own Chrome). Optional but recommended: add your password
echo         manager there first (Chrome Web Store: Bitwarden or 1Password) so it fills logins for you.
echo         Then sign in to LinkedIn (and to instagram.com in a new tab) yourself.
echo         Then come back to this window and press Enter.
"%PY%" -m jobhunter social --login
echo Step 2: setting up the scheduled task (every 3 hours)...
schtasks /create /f /sc hourly /mo 3 /tn "Job Hunter social" /tr "\"%~dp0social-check.bat\"" >/dev/null && echo Done.
echo.
echo To stop it: run  schtasks /delete /tn "Job Hunter social" /f   or set  enabled: false  under social: in config.yaml.
pause
