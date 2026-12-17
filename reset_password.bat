@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Сначала запусти run.bat один раз: он поставит зависимости.
  pause
  exit /b 1
)
echo Перед сбросом закрой окно run.bat, если оно открыто.
.venv\Scripts\python -m server.reset_password
pause
