@echo off
setlocal
cd /d "%~dp0"
set "PYX=%~dp0.venv311\Scripts\python.exe"
if not exist "%PYX%" (
    echo The Python environment does not exist yet - run setup.bat first.
    pause
    exit /b 1
)
"%PYX%" scripts\bootstrap.py --check --dest "%CD%"
echo.
pause
