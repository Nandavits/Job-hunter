@echo off
REM Job Hunter for many users on this laptop: load balancer + 2 API copies + 3 workers + PostgreSQL.
REM First start: creates data\multi\multi.env with random database passwords and an invite code.
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Start it, wait until it is green, then run this again. & pause & exit /b 1)
if not exist data\multi mkdir data\multi
if exist data\multi\multi.env goto haveenv
powershell -NoProfile -Command "function R{-join ((48..57)+(97..122) | Get-Random -Count 24 | ForEach-Object {[char]$_})}; $t = 'MULTI_DB_PASSWORD=' + (R) + [Environment]::NewLine + 'MULTI_APP_DB_PASSWORD=' + (R) + [Environment]::NewLine + 'MULTI_INVITE_CODE=' + (R) + [Environment]::NewLine + 'MULTI_PUBLIC_URL=http://localhost:8080'; Set-Content -Encoding ascii -Path data\multi\multi.env -Value $t"
echo Created data\multi\multi.env
:haveenv
set ENVS=--env-file data\multi\multi.env
if exist .env set ENVS=--env-file .env --env-file data\multi\multi.env
docker compose -f docker-compose.multi.yml %ENVS% up -d --build || (pause & exit /b 1)
echo.
echo Job Hunter for many users: http://localhost:8080
for /f "tokens=1,* delims==" %%a in ('findstr /b "MULTI_INVITE_CODE=" data\multi\multi.env') do echo Invite code for new users: %%b
echo Confirmation and password emails go to data\multi\outbox.log until a mailbox is set up (see docs\MULTIUSER.md).
echo More copies:  docker compose -f docker-compose.multi.yml %ENVS% up -d --scale api=4 --scale worker=6
echo Stop:         docker compose -f docker-compose.multi.yml %ENVS% down
start http://localhost:8080
pause
