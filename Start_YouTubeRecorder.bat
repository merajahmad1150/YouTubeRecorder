@echo off
setlocal EnableExtensions
title YouTube Recorder
cd /d "%~dp0"
set "UV_CACHE_DIR=%~dp0.uv_cache"
set "UV_PYTHON_INSTALL_DIR=%~dp0.uv_python"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYX=%~dp0.venv311\Scripts\python.exe"

REM load .env (if you made one) into the environment - lines starting with # are ignored
if exist ".env" for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do if not "%%A"=="" set "%%A=%%B"

if not exist "%PYX%" (
    echo [first run] The Python environment is not there yet - running setup.bat ...
    call "%~dp0setup.bat" /auto
    if errorlevel 1 goto :fail
)

where uv >nul 2>nul
if errorlevel 1 if exist "%~dp0runtime\uv\uv.exe" set "PATH=%~dp0runtime\uv;%PATH%"

REM keep yt-dlp current - YouTube changes often (quiet; skipped silently when offline)
where uv >nul 2>nul
if not errorlevel 1 (
    echo [update] Keeping yt-dlp current ...
    uv pip install --quiet --python "%PYX%" --upgrade-package yt-dlp -r requirements.txt
)

if not exist ".venv311\.optional_ok" if exist requirements-optional.txt call :optional

echo [run] Starting YouTube Recorder ...
"%PYX%" main.py %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto :crash
exit /b 0

:crash
echo.
echo ================================================================================
echo  The tool stopped with an error (code %RC%). The window stays open on purpose.
echo  The newest file in the  logs  folder has every detail - please send it for analysis.
echo ================================================================================
pause
exit /b %RC%

:fail
echo.
echo  Setup did not finish - read the messages above. The window stays open on purpose.
pause
exit /b 1

:optional
where uv >nul 2>nul
if errorlevel 1 exit /b 0
echo [optional] Installing optional extras - drag and drop, face model package ...
set "OPT_FAIL=0"
for /f "usebackq eol=# tokens=*" %%L in ("requirements-optional.txt") do (
    uv pip install --quiet --python "%PYX%" "%%L"
    if errorlevel 1 set "OPT_FAIL=1"
)
if "%OPT_FAIL%"=="0" echo ok> ".venv311\.optional_ok"
if "%OPT_FAIL%"=="1" echo [optional] Some extras could not be installed - the app works without them.
exit /b 0
