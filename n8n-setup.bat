@echo off
title Job Hunter - n8n monitor setup
cd /d "%~dp0"
echo Starting n8n in Docker (first time: downloads about 400 MB)...
docker compose --profile n8n up -d n8n || (echo Docker is not running: start Docker Desktop and try again. & pause & exit /b 1)
set "ADDR="
for /f "tokens=1,* delims==" %%a in ('findstr /b "GMAIL_ADDRESS=" .env 2^>nul') do set "ADDR=%%b"
powershell -NoProfile -Command "$t=(Get-Content n8n\job-hunter-monitor.json -Raw).Replace('YOUR_GMAIL_ADDRESS','%ADDR%'); [IO.File]::WriteAllText((Join-Path (Get-Location) 'n8n\job-hunter-monitor.local.json'), $t)"
echo Waiting for n8n to start...
timeout /t 25 /nobreak >nul
docker compose exec -T n8n n8n import:workflow --input=/workflows/job-hunter-monitor.local.json
powershell -NoProfile -Command "$t=(Get-Content n8n\job-hunter-error-alert.json -Raw).Replace('YOUR_GMAIL_ADDRESS','%ADDR%'); [IO.File]::WriteAllText((Join-Path (Get-Location) 'n8n\job-hunter-error-alert.local.json'), $t)"
docker compose exec -T n8n n8n import:workflow --input=/workflows/job-hunter-error-alert.local.json
start "" http://localhost:5678
echo.
echo In the n8n page that opened:
echo  1. First time: create your n8n login (only on this computer).
echo  2. Open the workflow "Job Hunter monitor" and double-click the last box "6. Email me".
echo  3. Credential: Create new SMTP account. Host smtp.gmail.com, port 465, SSL on,
echo     user = your Gmail address, password = your Gmail APP password (the same as GMAIL_APP_PASSWORD in .env).
echo     You type it into n8n yourself; Bitwarden / 1Password can fill it in.
echo  4. Save, then click Publish (top right).
echo  5. Open "Job Hunter monitor - error alert", pick the same SMTP account in its email box, save.
echo  6. In "Job Hunter monitor": ... menu (top) ^> Settings ^> Error workflow = the error alert, save, publish.
echo.
pause
