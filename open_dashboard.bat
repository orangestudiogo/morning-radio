@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在啟動「早安咖啡聊世界」全平台監看網頁...
python dashboard_server.py
pause
