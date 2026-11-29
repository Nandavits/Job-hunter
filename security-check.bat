@echo off
title Job Hunter - security check (changes nothing)
cd /d "%~dp0"
echo === Windows Firewall (should be ON for Domain, Private and Public) ===
powershell -NoProfile -Command "Get-NetFirewallProfile | Format-Table Name,Enabled -AutoSize"
echo === Job Hunter ports: who can reach them (should all be 127.0.0.1 = only this laptop) ===
powershell -NoProfile -Command "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 5433,5678,8095,8765,2375,2376 } | Sort-Object LocalPort | Format-Table LocalAddress,LocalPort -AutoSize"
echo   (2375/2376 should NOT appear: that would be Docker open to the network)
echo === Disk encryption (BitLocker / device encryption) ===
manage-bde -status C: 2>nul | findstr /i "Protection Conversion" || echo   Run this file as administrator to see BitLocker status, or check Settings ^> Privacy ^& security ^> Device encryption.
echo === Secrets kept out of GitHub ===
git check-ignore -q .env && echo   .env: not uploaded (good) || echo   WARNING: .env is not ignored by git
git check-ignore -q config/profile.yaml && echo   profile.yaml: not uploaded (good) || echo   WARNING: profile.yaml is not ignored by git
git check-ignore -q data/x && echo   data folder: not uploaded (good) || echo   WARNING: data is not ignored by git
echo.
pause
