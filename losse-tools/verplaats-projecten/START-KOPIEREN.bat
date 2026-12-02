@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0KOPIEER-PROJECTEN-NAAR-SHARE.ps1"
exit /b %ERRORLEVEL%
