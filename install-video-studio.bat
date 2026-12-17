@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title My Duet: видео в любом стиле

if not exist .venv\Scripts\python.exe (
  echo Сначала запусти install-desktop.bat: он создаёт окружение приложения.
  pause
  exit /b 1
)

rem ---- 1. Pillow и numpy для того python, которым агент запускает studio.py
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if defined PY (
  echo Ставлю Pillow и numpy для %PY% ...
  %PY% -m pip install -q --user pillow numpy
) else (
  echo Не нашёл python в PATH: агент не сможет запускать studio.py. Поставь Python 3.12 с галочкой "Add python.exe to PATH".
)

rem ---- 2. Движок, навыки и агенты в набор my-duet
.venv\Scripts\python addons\video-studio\install.py
echo.
pause
