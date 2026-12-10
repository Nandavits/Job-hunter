@echo off
rem Links this laptop to Jako on your server (WhatsApp, apps, files) and stops the laptop's own Jako.
rem The link details are in data\jako-cloud.json (server address + secret key). Delete that file to go back.
cd /d "%~dp0"
if not exist data\jako-cloud.json (
  echo No server link yet: data\jako-cloud.json is missing.
  pause
  exit /b 1
)
docker compose stop jako >nul 2>&1
call jako-laptop-link.bat
