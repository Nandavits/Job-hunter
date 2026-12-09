@echo off
REM Stops Job Hunter for many users. With "wipe": also deletes its database (all multi-user accounts and jobs).
REM Your normal Job Hunter and Sahaya are not touched.
cd /d "%~dp0"
set ENVS=--env-file data\multi\multi.env
if exist .env set ENVS=--env-file .env --env-file data\multi\multi.env
if /i "%1"=="wipe" (docker compose -f docker-compose.multi.yml %ENVS% down -v) else (docker compose -f docker-compose.multi.yml %ENVS% down)
