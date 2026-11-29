@echo off
title Job Hunter - backup
cd /d "%~dp0"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd_HHmm"') do set "STAMP=%%d"
if not exist backups mkdir backups
echo Saving your jobs and applications (database)...
docker compose exec -T db pg_dump -U jobhunter jobhunter > "backups\jobs-%STAMP%.sql" || echo   Database not saved: is Docker Desktop running?
echo Saving your settings, CV data and history...
set "TMPB=%TEMP%\jobhunter-backup-%STAMP%"
robocopy config "%TMPB%\config" /E /R:0 /W:0 /NFL /NDL /NJH /NJS >nul
robocopy data "%TMPB%\data" /E /R:0 /W:0 /XD browser-profile /NFL /NDL /NJH /NJS >nul
if exist .env copy /y .env "%TMPB%\.env" >nul
powershell -NoProfile -Command "Compress-Archive -Force -Path '%TMPB%\*' -DestinationPath backups\settings-%STAMP%.zip"
rmdir /s /q "%TMPB%"
echo.
echo Saved in the backups folder. It holds your keys (.env) and personal data:
echo copy it to a USB stick or an encrypted cloud folder, and never upload it anywhere public.
pause
