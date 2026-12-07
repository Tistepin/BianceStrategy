@echo off
REM ============================================================
REM  Start the local dashboard (browser opens automatically).
REM  http://127.0.0.1:8765/   -- close this window to stop it.
REM
REM  NOTE: keep this file pure ASCII. cmd.exe reads .bat in the
REM  OEM codepage (GBK here); UTF-8 Chinese comments get mangled.
REM ============================================================

chcp 65001 >nul
cd /d "%~dp0.."

echo Starting dashboard, browser will open automatically ...
python -m live.web

REM Pause so errors stay visible instead of the window closing.
pause
