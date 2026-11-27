@echo off
setlocal
cd /d "%~dp0"
"%~dp0build-kit\python\python.exe" "%~dp0build-kit\tools\mp_server.py" --port 5577 --name "Hyrule Challenge Mode" --state "%~dp0room\progress.json" %*
set "room_status=%errorlevel%"
if not "%room_status%"=="0" pause
exit /b %room_status%
