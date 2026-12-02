@echo off
setlocal
cd /d "%~dp0"
if not exist "runtime\python.exe" goto missing
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0START-APPLICATIE.ps1"
if errorlevel 1 goto failed
echo.
echo The application has started; use the URL shown above.
exit /b 0
:failed
echo.
echo ERROR: the application did not start.
echo See data\logs\start-stderr.log and data\logs\application.log.
pause
exit /b 1
:missing
echo ERROR: runtime\python.exe is missing. Extract the complete ZIP again.
pause
exit /b 1
