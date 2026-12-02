@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0STOP-APPLICATIE.ps1"
if errorlevel 1 (
  echo.
  echo ERROR: the application was not stopped.
  pause
  exit /b 1
)
exit /b 0
