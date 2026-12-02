@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0VERWIJDER-GEKOPIEERDE-PROJECTEN.ps1"
exit /b %ERRORLEVEL%
