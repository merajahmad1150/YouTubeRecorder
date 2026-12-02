@echo off
REM One click: scan for secrets -> commit every change -> push to GitHub.
REM Optional:  Push_Changes.bat "what I changed"
setlocal
title Push changes to GitHub
cd /d "%~dp0"
set "PYX="
if exist ".venv311\Scripts\python.exe" set "PYX=.venv311\Scripts\python.exe"
if not defined PYX where py >nul 2>nul && set "PYX=py -3"
if not defined PYX where python >nul 2>nul && set "PYX=python"
if not defined PYX (
    echo No Python found. Run setup.bat once, then run this again.
    pause
    exit /b 1
)
if "%~1"=="" (
    %PYX% scripts\publish.py --yes --no-browser
) else (
    %PYX% scripts\publish.py --yes --no-browser -m "%~1"
)
echo.
pause
