@echo off
REM After signing up: copies the jobs, statuses and profile of your normal Job Hunter into the newest
REM multi-user account and makes it admin. Nothing in your normal Job Hunter is changed (read-only).
cd /d "%~dp0"
set ENVS=--env-file data\multi\multi.env
if exist .env set ENVS=--env-file .env --env-file data\multi\multi.env
set LOG=data\multi\trial.log
set RUN=docker compose -f docker-compose.multi.yml %ENVS% run --rm --no-deps -v "%cd%\config:/app/config-me:ro" -v "%cd%\data:/app/legacy:ro" worker python -m jobhunter multi
echo === %date% %time% === > %LOG%
%RUN% import-legacy latest --from postgresql+psycopg://jobhunter:jobhunter@host.docker.internal:5433/jobhunter --fallback sqlite:////app/legacy/jobs.db --config-dir /app/config-me >> %LOG% 2>&1
%RUN% make-admin latest >> %LOG% 2>&1
echo === done === >> %LOG%
type %LOG%
echo.
echo Open http://localhost:8080 and refresh: your jobs are there.
pause
