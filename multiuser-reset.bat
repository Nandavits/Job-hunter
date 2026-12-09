@echo off
REM Wipes the MULTI-USER database (all its accounts and jobs) and starts it fresh. Your normal Job Hunter is not touched.
cd /d "%~dp0"
set ENVS=--env-file data\multi\multi.env
if exist .env set ENVS=--env-file .env --env-file data\multi\multi.env
docker compose -f docker-compose.multi.yml %ENVS% down -v
call multiuser-start.bat
