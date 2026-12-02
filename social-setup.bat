@echo off
title Job Hunter - social reader setup
cd /d "%~dp0"
set PYTHONUTF8=1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
echo.
echo The social reader looks through LinkedIn and Instagram posts for job sites, every 2 hours.
echo It only reads (never likes, posts, messages or connects) and stops at any security check.
echo LinkedIn and Instagram do not allow automated reading: your accounts may be restricted or banned.
echo.
"%PY%" -c "import pathlib,re;p=pathlib.Path('config/config.yaml');s=p.read_text(encoding='utf-8');s=s if re.search(r'(?m)^social:',s) else s.rstrip()+'\n\nsocial:\n  enabled: true\n  max_pages_per_run: 6\n  scrolls: 4\n';p.write_text(s,encoding='utf-8')"
echo Step 1: a browser window opens (Job Hunter's own, separate from your normal browser).
echo         Sign in to LinkedIn there and tick "Keep me signed in" (Instagram: instagram.com in a new tab).
echo         When your LinkedIn feed shows, CLOSE that browser window. Setup then continues by itself.
"%PY%" -m jobhunter social --login
echo Step 2: setting up the scheduled task (every 2 hours)...
schtasks /create /f /sc hourly /mo 2 /tn "Job Hunter social" /tr "%~dp0social-check.bat" && echo Done.
echo.
echo To stop it: run  schtasks /delete /tn "Job Hunter social" /f   or set  enabled: false  under social: in config.yaml.
pause
