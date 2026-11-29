@echo off
title Job Hunter - backup
cd /d "%~dp0"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd_HHmm"') do set "STAMP=%%d"
if not exist backups mkdir backups
echo Saving your jobs and applications (database)...
docker compose exec -T db pg_dump -U jobhunter jobhunter > "backups\jobs-%STAMP%.sql" || echo   Database not saved: is Docker Desktop running?
echo Saving your settings, CV data and history...
powershell -NoProfile -Command "Compress-Archive -Force -Path config,data,.env -DestinationPath backups\settings-%STAMP%.zip"
echo.
echo Saved in the backups folder. It holds your keys (.env) and personal data:
echo copy it to a USB stick or an encrypted cloud folder, and never upload it anywhere public.
pause
