@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0LDAP-TEST.ps1"
echo.
echo Log files are in the logs folder.
pause
