@echo off
REM ============================================================
REM  Run the daily scan once (same as: python -m live.run_daily).
REM  Arguments are passed through, e.g.
REM      run_daily.bat --no-fetch --notify console
REM
REM  NOTE: keep this file pure ASCII. cmd.exe reads .bat in the
REM  OEM codepage (GBK here); UTF-8 Chinese comments get mangled.
REM ============================================================

REM Switch to UTF-8 so Chinese output from python shows correctly.
chcp 65001 >nul

REM Move to project root (this file lives in live\, so .. is the root).
cd /d "%~dp0.."

REM Make sure the log directory exists (config.py also creates it).
if not exist "%~dp0..\live\logs" mkdir "%~dp0..\live\logs" 2>nul

REM Prefer python from PATH; fall back to the absolute path.
set PY=python
where python >nul 2>nul || set PY="C:\Users\Tistben\AppData\Local\Programs\Python\Python311\python.exe"

%PY% -m live.run_daily %*

REM Keep a note when it fails (scheduler runs have no visible window).
set RC=%ERRORLEVEL%
if not "%RC%"=="0" (
  echo [%date% %time%] run_daily exit code %RC% >> "%~dp0..\live\logs\last_error.txt"
)

REM Double-clicked (no args)? Keep the window open so you can read the result.
REM Scripted/scheduled runs always pass args, so they exit immediately.
if "%~1"=="" pause

exit /b %RC%
