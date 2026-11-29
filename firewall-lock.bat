@echo off
title Job Hunter - firewall lock (run as administrator)
net session >nul 2>&1 && goto :admin
echo Windows will ask for administrator rights: click Yes.
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b
:admin
echo Turning the Windows Firewall on for all networks...
netsh advfirewall set allprofiles state on
echo Blocking other computers from Job Hunters ports (5433 database, 5678 n8n, 8095 dashboard, 8765 Jako, 2375/2376 Docker)...
netsh advfirewall firewall delete rule name="Job Hunter - block from network" >nul 2>&1
netsh advfirewall firewall add rule name="Job Hunter - block from network" dir=in action=block protocol=TCP localport=5433,5678,8095,8765,2375,2376 remoteip=any profile=any
echo.
echo Done. Your own laptop still reaches everything (127.0.0.1 is not affected); other computers on any
echo network (cafe, university, home Wi-Fi) cannot. Undo: netsh advfirewall firewall delete rule name="Job Hunter - block from network"
pause
