@echo off
REM Trial with your own account on this laptop: fresh multi-user database (removes the load-test users),
REM no automatic 30-minute search (your normal Job Hunter keeps searching). Then sign up in the browser
REM with the invite code shown at the end, and run multiuser-trial-import.bat.
cd /d "%~dp0"
set ENVS=--env-file data\multi\multi.env
if exist .env set ENVS=--env-file .env --env-file data\multi\multi.env
docker compose -f docker-compose.multi.yml %ENVS% down -v
set MULTI_NO_SCHEDULE=1
call multiuser-start.bat
