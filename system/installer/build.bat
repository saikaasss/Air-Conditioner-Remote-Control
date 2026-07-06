@echo off
setlocal EnableDelayedExpansion

echo ====================================
echo  CybercafeAC - Build Script
echo ====================================

set "PROJECT_ROOT=%~dp0.."
set "SERVER_DIR=%PROJECT_ROOT%\server"
set "INSTALLER_DIR=%~dp0"
set "ISCC_EXE=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
set "CONDA_UPWORK_DIR=E:\conda\envs\upwork"
set "CONDA_UPWORK_PYTHON=%CONDA_UPWORK_DIR%\python.exe"
set "CONDA_ENV_DIR="

if not "%PYTHON_EXE%"=="" (
    set PYTHON_CMD="%PYTHON_EXE%"
) else if exist "%CONDA_UPWORK_PYTHON%" (
    set PYTHON_CMD="%CONDA_UPWORK_PYTHON%"
    set "CONDA_ENV_DIR=%CONDA_UPWORK_DIR%"
) else (
    set PYTHON_CMD=python
)

if not "!CONDA_ENV_DIR!"=="" (
    set "CONDA_PREFIX=!CONDA_ENV_DIR!"
    set "PATH=!CONDA_ENV_DIR!;!CONDA_ENV_DIR!\Library\bin;!CONDA_ENV_DIR!\DLLs;!CONDA_ENV_DIR!\Scripts;!PATH!"
)

echo Checking Python version...
%PYTHON_CMD% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo.
    echo Python 3.11 or newer is required.
    echo Current command failed: !PYTHON_CMD!
    echo Expected conda env python: !CONDA_UPWORK_PYTHON!
    echo If Python 3.11 is installed elsewhere, run:
    echo   set PYTHON_EXE=C:\Path\To\Python311\python.exe
    echo   build.bat
    pause
    exit /b 1
)

echo Checking dependencies...
%PYTHON_CMD% -m pip install -r "%SERVER_DIR%\requirements.txt" --quiet
if errorlevel 1 goto build_failed
%PYTHON_CMD% -m pip install pyinstaller --quiet
if errorlevel 1 goto build_failed

if not exist "%SERVER_DIR%\data\mijia\spec_cache" mkdir "%SERVER_DIR%\data\mijia\spec_cache"

echo Building...
cd /d "%SERVER_DIR%"

%PYTHON_CMD% -m PyInstaller --noconfirm --clean CybercafeACServer.spec
if errorlevel 1 goto build_failed

echo.
if exist dist\CybercafeACServer (
    echo Build succeeded. Output: server\dist\CybercafeACServer
) else (
    goto build_failed
)

if exist "!ISCC_EXE!" (
    echo Building installer...
    cd /d "%INSTALLER_DIR%"
    "!ISCC_EXE!" setup.iss
    if errorlevel 1 goto build_failed
    echo Installer output: installer\output\CybercafeACServer_Setup.exe
) else (
    echo Inno Setup compiler not found: !ISCC_EXE!
    echo Open installer\setup.iss with Inno Setup to generate the installer.
)

echo.
echo Done.
pause
exit /b 0

:build_failed
echo.
echo Build failed. Please check the error messages above.
pause
exit /b 1
