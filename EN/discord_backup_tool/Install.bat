@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Installing Discord backup tool dependencies...
py -m pip install -r requirements.txt
if errorlevel 1 (
  echo Installation failed. Check that Python is installed.
  pause
  exit /b 1
)
echo Installation complete.
pause
