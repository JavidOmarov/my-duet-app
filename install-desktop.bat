@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title My Duet: установка программы

rem ---- 1. Python
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Не нашёл Python. Установи Python 3.12 или новее с https://www.python.org/downloads/windows/
  echo При установке поставь галочку "Add python.exe to PATH", потом запусти этот файл снова.
  pause
  exit /b 1
)

rem ---- 2. Настройки
if not exist .env (
  copy .env.example .env >nul
  echo Создал файл .env. Впиши ADMIN_PASSWORD и HERMES_API_KEY, сохрани и запусти этот файл снова.
  start "" notepad .env
  pause
  exit /b 1
)

rem ---- 3. Зависимости и окно программы
if not exist .venv\Scripts\python.exe (
  echo Создаю окружение...
  %PY% -m venv .venv || goto :fail
)
echo Ставлю зависимости, это займёт минуту...
.venv\Scripts\python -m pip install -q --upgrade pip
.venv\Scripts\python -m pip install -q -r requirements.txt || goto :fail

rem ---- 4. Останавливаем старый сервер, если run.bat ещё работает
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":3000" ^| findstr LISTENING') do taskkill /PID %%p /F >nul 2>&1

rem ---- 5. Ярлыки на рабочем столе и в меню Пуск
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0create-shortcut.ps1" || goto :fail

echo.
echo Готово. На рабочем столе и в меню Пуск появился ярлык "My Duet".
echo Сейчас программа откроется сама. Это окно можно закрыть.
start "" "%CD%\.venv\Scripts\pythonw.exe" "%CD%\desktop.py"
timeout /t 5 >nul
exit /b 0

:fail
echo.
echo Что-то пошло не так. Сделай скрин этого окна и пришли мне.
pause
exit /b 1
