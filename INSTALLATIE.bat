@echo off
setlocal
cd /d "%~dp0"
if not exist "data" mkdir "data"

echo DICOM Anonymisation Export - offline installation check
echo =======================================================

if not exist "runtime\python.exe" goto missing_runtime
if not exist "offline-assets\Weasis-4.7.2-portable-x86-64.zip" goto missing_weasis

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0CONTROLEER-PAKKET.ps1"
if errorlevel 1 goto invalid_package

"%~dp0runtime\python.exe" "%~dp0CONTROLEER-RUNTIME.py"
if errorlevel 1 goto invalid_package

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0INSTALLEER.ps1"
if errorlevel 1 goto install_failed

if not exist "data\jobs" mkdir "data\jobs"
if not exist "data\viewer" mkdir "data\viewer"

echo.
echo The package is complete and ready for configuration.
echo 1. The firewall rule for the web port from data\settings.json has been set up.
echo 2. Register the Storage SCP AE title and port in the PACS.
echo 3. Start the application with START.bat or as a managed Windows service.
echo 4. Open the URL and port shown by the installer.
echo 5. On a new installation the installer asks for a secure administrator password.
echo.
echo No internet connection or separate Python installation is required.
pause
exit /b 0

:install_failed
echo ERROR: the installation failed; the firewall could not be set up automatically.
echo See the installation log in data\logs.
echo Run this installer as administrator on Windows Server 2022.
pause
exit /b 1

:missing_runtime
echo ERROR: runtime\python.exe is missing. Extract the complete ZIP file again.
pause
exit /b 1

:missing_weasis
echo ERROR: the portable Weasis ZIP file is missing.
pause
exit /b 1

:invalid_package
echo ERROR: the package check failed. Do not use this package.
pause
exit /b 1
