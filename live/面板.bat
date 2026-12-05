@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo 正在启动面板，浏览器会自动打开…
python -m live.web
pause
