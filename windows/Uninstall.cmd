@echo off
setlocal
set "script=%~dp0Uninstall.ps1"
cd /d "%TEMP%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%script%"
set "result=%errorlevel%"
pause
exit /b %result%
