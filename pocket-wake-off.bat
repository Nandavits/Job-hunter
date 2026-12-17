@echo off
rem Stops the "Hey Pocket" listener (the microphone is no longer used). Everything else keeps running.
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*jako.wake*' } | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }"
echo The Hey Pocket listener is off.
timeout /t 3 >nul
