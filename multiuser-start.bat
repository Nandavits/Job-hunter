@echo off
REM Job Hunter for many users on this laptop: load balancer + 2 API copies + 3 workers + PostgreSQL.
REM First start: creates data\multi\multi.env with random database passwords and an invite code.
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Start it, wait until it is green, then run this again. & pause & exit /b 1)
if not exist data\multi mkdir data\multi
if exist data\multi\multi.env for %%f in (data\multi\multi.env) do if %%~zf GTR 0 goto haveenv
for /f %%g in ('powershell -NoProfile -Command "[guid]::NewGuid().ToString('N')"') do set P1=%%g
for /f %%g in ('powershell -NoProfile -Command "[guid]::NewGuid().ToString('N')"') do set P2=%%g
for /f %%g in ('powershell -NoProfile -Command "[guid]::NewGuid().ToString('N').Substring(0,12)"') do set P3=%%g
> data\multi\multi.env echo MULTI_DB_PASSWORD=%P1%
>> data\multi\multi.env echo MULTI_APP_DB_PASSWORD=%P2%
>> data\multi\multi.env echo MULTI_INVITE_CODE=%P3%
>> data\multi\multi.env echo MULTI_PUBLIC_URL=http://localhost:8080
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
