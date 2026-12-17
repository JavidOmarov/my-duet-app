@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title My Duet

rem ---- 1. Python
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Не нашёл Python. Установи Python 3.12 или новее с https://www.python.org/downloads/windows/
  echo При установке поставь галочку "Add python.exe to PATH", потом запусти run.bat снова.
  pause
  exit /b 1
)

rem ---- 2. Настройки
if not exist .env (
  copy .env.example .env >nul
  echo Создал файл .env. Сейчас он откроется в Блокноте.
  echo Впиши ADMIN_PASSWORD и HERMES_API_KEY, сохрани и запусти run.bat снова.
  start "" notepad .env
  pause
  exit /b 1
)

rem ---- 3. Зависимости (только в первый раз)
if not exist .venv\Scripts\python.exe (
  echo Первый запуск: ставлю зависимости, это займёт минуту...
  %PY% -m venv .venv || goto :fail
  .venv\Scripts\python -m pip install --upgrade pip -q
  .venv\Scripts\python -m pip install -q -r requirements.txt || goto :fail
)

rem ---- 4. Запуск
set OPEN_BROWSER=1
.venv\Scripts\python -m server
pause
exit /b 0

:fail
echo.
echo Не получилось поставить зависимости. Проверь интернет и запусти run.bat ещё раз.
echo Если не помогло, удали папку .venv и попробуй снова.
pause
exit /b 1
