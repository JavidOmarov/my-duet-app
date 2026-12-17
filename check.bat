@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Сначала запусти run.bat один раз: он поставит зависимости.
  pause
  exit /b 1
)
.venv\Scripts\python -m server.check
pause
