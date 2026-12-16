@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0"
if errorlevel 1 (
    echo Could not open the AITrain project directory.
    if /I not "%~1"=="--no-pause" pause
    exit /b 1
)

set "BUILD_RESULT=1"
set "BUILD_ENV=%CD%\.venv-windows"
set "BUILD_PYTHON=%BUILD_ENV%\Scripts\python.exe"
set "PYTHON_CHECK=import sys, sysconfig; sys.exit(sys.version_info[:2] < (3, 11) or sysconfig.get_platform() != 'win-amd64')"
set "PYTHONHOME="
set "PYTHONPATH="

if exist "%BUILD_PYTHON%" goto build

if defined AITRAIN_BUILD_PYTHON (
    set PYTHON_COMMAND="%AITRAIN_BUILD_PYTHON%"
    goto create_env
)

py -3 -c "%PYTHON_CHECK%" >nul 2>&1
if not errorlevel 1 (
    set "PYTHON_COMMAND=py -3"
    goto create_env
)

python -c "%PYTHON_CHECK%" >nul 2>&1
if not errorlevel 1 (
    set "PYTHON_COMMAND=python"
    goto create_env
)

echo Windows x64 Python 3.11 or newer was not found.
echo Make py or python available, or set AITRAIN_BUILD_PYTHON to the full path to python.exe.
goto finish

:create_env
%PYTHON_COMMAND% -c "%PYTHON_CHECK%" >nul 2>&1
if errorlevel 1 (
    echo The selected interpreter must be Windows x64 Python 3.11 or newer.
    goto finish
)
echo Creating the Windows build environment with Python venv...
%PYTHON_COMMAND% -m venv "%BUILD_ENV%"
if errorlevel 1 goto finish

:build
"%BUILD_PYTHON%" -c "%PYTHON_CHECK%" >nul 2>&1
if errorlevel 1 (
    echo The existing build environment is invalid. Recreate .venv-windows using Windows x64 Python 3.11 or newer.
    goto finish
)

echo Installing desktop build dependencies...
"%BUILD_PYTHON%" -m pip install --disable-pip-version-check -r requirements-desktop.txt -r requirements-local.txt "pyinstaller>=6.13,<7"
if errorlevel 1 goto finish

"%BUILD_PYTHON%" packaging\windows\build.py
if errorlevel 1 goto finish
set "BUILD_RESULT=0"
echo For an installer, open Build-Setup.iss in Inno Setup and select Build ^> Compile.

:finish
if not "%BUILD_RESULT%"=="0" echo Windows build failed. See the messages above.
popd
if /I not "%~1"=="--no-pause" pause
exit /b %BUILD_RESULT%
