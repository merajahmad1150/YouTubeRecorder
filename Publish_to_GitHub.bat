@echo off
setlocal
title Publish YouTube Recorder to GitHub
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
%PYX% scripts\publish.py %*
echo.
pause
