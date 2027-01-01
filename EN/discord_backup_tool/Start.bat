@echo off
chcp 65001 >nul
cd /d "%~dp0"
py discord_server_backup.py
pause
