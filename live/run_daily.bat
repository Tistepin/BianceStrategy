@echo off
chcp 65001 >nul
cd /d "%~dp0.."
if exist "%~dp0..\live\logs" (mkdir "%~dp0..\live\logs" 2>nul)

set PY=python
where python >nul 2>nul || set PY="C:\Users\Tistben\AppData\Local\Programs\Python\Python311\python.exe"

%PY% -m live.run_daily %*
set RC=%ERRORLEVEL%
if not "%RC%"=="0" (
  echo [%date% %time%] run_daily 退出码 %RC% >> "%~dp0..\live\logs\last_error.txt"
)
exit /b %RC%
