@echo off
REM One-time: stops the multi-user system and deletes the load-test database. Delete this file afterwards.
cd /d "%~dp0"
call multiuser-stop.bat wipe > data\multi\stop.log 2>&1
echo stopped >> data\multi\stop.log
