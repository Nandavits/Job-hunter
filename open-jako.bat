@echo off
rem Opens the Jako window (the desktop "Jako" icon). Starts Jako first if it isn't running.
cd /d "%~dp0"
if exist data\jako-stopped.flag del data\jako-stopped.flag
set "JAKO=http://localhost:8765"
if exist data\jako-cloud.json for /f "usebackq delims=" %%u in (`powershell -NoProfile -Command "(Get-Content data\jako-cloud.json -Raw | ConvertFrom-Json).url"`) do set "JAKO=%%u"
curl -s -m 5 -o nul %JAKO%/api/health
if errorlevel 1 (
  call start-jako.bat --boot
  exit /b 0
)
call :openjako
exit /b 0

:openjako
rem Own window, own profile: Jako may speak without a click, and the microphone choice is remembered.
set "BROWSER="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "BROWSER=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER (
  start "" "%JAKO%"
  exit /b 0
)
start "" "%BROWSER%" --app=%JAKO% --user-data-dir="%CD%\data\jako-window" --autoplay-policy=no-user-gesture-required --start-maximized --no-first-run --no-default-browser-check
exit /b 0

