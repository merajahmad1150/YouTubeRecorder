@echo off
setlocal EnableExtensions
title YouTube Recorder - setup
cd /d "%~dp0"
set "AUTO=0"
if /i "%~1"=="/auto" set "AUTO=1"
set "UV_CACHE_DIR=%~dp0.uv_cache"
set "UV_PYTHON_INSTALL_DIR=%~dp0.uv_python"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYX=%~dp0.venv311\Scripts\python.exe"

call :log "=== YouTube Recorder setup - everything stays inside this folder: %CD% ==="

call :log "STEP 1/6  Looking for Astral uv ..."
where uv >nul 2>nul
if errorlevel 1 if exist "%~dp0runtime\uv\uv.exe" set "PATH=%~dp0runtime\uv;%PATH%"
where uv >nul 2>nul
if errorlevel 1 (
    call :log "uv was not found - installing it into runtime\uv inside this folder ..."
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$env:UV_INSTALL_DIR='%~dp0runtime\uv'; $env:UV_NO_MODIFY_PATH='1'; irm https://astral.sh/uv/install.ps1 | iex"
    if errorlevel 1 goto :fail
    set "PATH=%~dp0runtime\uv;%PATH%"
)
where uv >nul 2>nul
if errorlevel 1 goto :fail
for /f "delims=" %%v in ('uv --version') do call :log "uv found: %%v"

call :log "STEP 2/6  Python environment .venv311 with Python 3.11 ..."
if exist "%PYX%" (
    call :log "environment already exists - keeping it"
) else (
    uv venv .venv311 --python 3.11
    if errorlevel 1 goto :fail
    call :log "environment created"
)

call :log "STEP 3/6  Installing the required packages with uv pip ..."
uv pip install --python "%PYX%" -r requirements.txt
if errorlevel 1 goto :fail
call :log "required packages installed"

call :log "STEP 4/6  Installing optional extras one by one - a failure here is not a problem ..."
if exist requirements-optional.txt (
    for /f "usebackq eol=# tokens=*" %%L in ("requirements-optional.txt") do (
        call :log "optional: %%L"
        uv pip install --quiet --python "%PYX%" "%%L"
        if errorlevel 1 call :log "  could not install %%L - the app works without it"
    )
)

call :log "STEP 5/6  Folders, .env, clean-up ..."
for %%D in (logs recordings temp models config) do if not exist "%%D" mkdir "%%D"
if not exist ".env" if exist ".env.example" (
    copy /y ".env.example" ".env" >nul
    call :log "created .env from .env.example - the tool needs no keys today, fill it in only if a feature asks for it"
)
if exist "ui\main_window.py" if exist "ui\" (
    rmdir /s /q "gui"
    call :log "removed the old gui folder - it is called ui now"
)

call :log "STEP 6/6  Checking what is present and what is missing ..."
"%PYX%" scripts\bootstrap.py --check --dest "%CD%"

echo.
call :log "SETUP FINISHED."
echo.
echo   To start the tool, run:   Start_YouTubeRecorder.bat
echo   (or double-click it, or use the Desktop shortcut)
echo.
if "%AUTO%"=="0" pause
exit /b 0

:fail
echo.
call :log "SETUP FAILED - read the message above this line. The window stays open so you can copy it."
echo.
if "%AUTO%"=="0" pause
exit /b 1

:log
echo [%time:~0,8%] %~1
exit /b 0
