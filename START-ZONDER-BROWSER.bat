@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not exist "runtime\python.exe" (
    echo ERROR: first run INSTALLATIE.bat from the fully extracted folder.
    pause
    exit /b 1
)
"%~dp0runtime\python.exe" "%~dp0run.py"
pause
