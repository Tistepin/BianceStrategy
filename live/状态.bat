@echo off
REM ============================================================
REM  Check whether the daily job and local panel are running.
REM  Same as:  python -m live.status
REM
REM  NOTE: keep this file pure ASCII. cmd.exe reads .bat in the
REM  OEM codepage (GBK here); UTF-8 Chinese comments get mangled
REM  and can break into commands.
REM ============================================================

chcp 65001 >nul
cd /d "%~dp0.."

python -m live.status

pause
