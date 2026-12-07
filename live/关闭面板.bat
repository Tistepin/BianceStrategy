@echo off
REM ============================================================
REM  Stop the local dashboard (the process listening on port 8765).
REM  Same as:  python -m live.panel_ctl stop
REM
REM  NOTE: keep this file pure ASCII. cmd.exe reads .bat in the
REM  OEM codepage (GBK here); UTF-8 Chinese comments get mangled.
REM ============================================================

chcp 65001 >nul
cd /d "%~dp0.."

python -m live.panel_ctl stop

REM Keep the window open so the result is readable.
pause
