@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Discord sunucu yedekleme aracinin kutuphaneleri kuruluyor...
py -m pip install -r requirements.txt
if errorlevel 1 (
  echo Kurulum basarisiz. Python kurulumunu kontrol edin.
  pause
  exit /b 1
)
echo Kurulum tamamlandi.
pause
