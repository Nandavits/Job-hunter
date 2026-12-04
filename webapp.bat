@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Job Hunter - web app (keep this window open)
rem Starts the Job Hunter web app on this laptop and a free Cloudflare tunnel, so your friends can use it.
rem Close this window (and the two small ones it opens) to switch it off again.
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo The dashboard is not installed yet. Run dashboard.bat once first.
  pause & exit /b 1
)
"%PY%" -c "import httpx" 2>nul || "%PY%" -m pip install -q -r requirements-dashboard.txt
if not exist data\web mkdir data\web

set "CF=cloudflared"
where cloudflared >nul 2>nul || (
  if exist "%ProgramFiles(x86)%\cloudflared\cloudflared.exe" (set "CF=%ProgramFiles(x86)%\cloudflared\cloudflared.exe") else if exist "%ProgramFiles%\cloudflared\cloudflared.exe" (set "CF=%ProgramFiles%\cloudflared\cloudflared.exe") else (
    echo The free Cloudflare tunnel program ^(cloudflared^) is not installed.
    echo Press a key to install it from Microsoft's winget store ^(official Cloudflare package^), or close this window.
    pause >nul
    winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
    if exist "%ProgramFiles(x86)%\cloudflared\cloudflared.exe" set "CF=%ProgramFiles(x86)%\cloudflared\cloudflared.exe"
    if exist "%ProgramFiles%\cloudflared\cloudflared.exe" set "CF=%ProgramFiles%\cloudflared\cloudflared.exe"
  )
)

echo Starting the web app...
start "Job Hunter web app" /min "%PY%" -m jobhunter webapp --port 8100
del data\web\tunnel.log 2>nul
start "Job Hunter tunnel" /min "!CF!" tunnel --no-autoupdate --url http://127.0.0.1:8100 --logfile data\web\tunnel.log

echo Waiting for the public address (up to a minute)...
set "URL="
for /l %%i in (1,1,30) do if not defined URL (
  timeout /t 2 /nobreak >nul
  for /f "usebackq delims=" %%u in (`powershell -NoProfile -Command "$m = Select-String -Path 'data\web\tunnel.log' -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' -ErrorAction SilentlyContinue | Select-Object -First 1; if ($m) { $m.Matches[0].Value }"`) do set "URL=%%u"
)
if not defined URL (
  echo Could not get the address. Look at data\web\tunnel.log
  pause & exit /b 1
)
echo !URL!> data\web\public-url.txt
set /p CODE=<data\web\invite.txt
echo.
echo ==========================================================
echo  Job Hunter web app is ON
echo  Address:      !URL!
echo  Invite code:  !CODE!
echo  Share both with your friends. The address changes every time you start this.
echo  Keep the laptop on and plugged in, and this window open.
echo ==========================================================
start "" "!URL!/signup"
pause >nul
