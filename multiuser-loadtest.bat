@echo off
REM Load test through the real load balancer: 100 test users, 3000 test jobs, then removed again.
REM Results: data\multi\loadtest.log
cd /d "%~dp0"
set ENVS=--env-file data\multi\multi.env
if exist .env set ENVS=--env-file .env --env-file data\multi\multi.env
set DC=docker compose -f docker-compose.multi.yml %ENVS%
set RUN=%DC% run --rm --no-deps -v "%cd%\scripts:/app/scripts:ro" worker python scripts/multi_loadtest.py
set LOG=data\multi\loadtest.log
echo === Load test %date% %time% === > %LOG%
%DC% ps >> %LOG% 2>&1
echo --- seed >> %LOG%
%RUN% seed --users 100 --jobs 3000 >> %LOG% 2>&1
echo --- scoring by the 3 workers >> %LOG%
%RUN% match >> %LOG% 2>&1
echo --- 100 users at once through the load balancer >> %LOG%
%RUN% http --urls http://lb --users 100 --rounds 5 >> %LOG% 2>&1
echo --- one API copy stopped: the load balancer must hide it >> %LOG%
for /f %%c in ('%DC% ps -q api') do (set ONE=%%c)
docker stop %ONE% >> %LOG% 2>&1
%RUN% http --urls http://lb --users 100 --rounds 3 >> %LOG% 2>&1
docker start %ONE% >> %LOG% 2>&1
echo --- sign-in rate limit >> %LOG%
%RUN% ratelimit --urls http://lb >> %LOG% 2>&1
echo --- cleanup >> %LOG%
%RUN% cleanup >> %LOG% 2>&1
echo === done === >> %LOG%
type %LOG%
