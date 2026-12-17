#!/usr/bin/env bash
# Запуск My Duet на Linux, macOS или WSL. Первый раз ставит зависимости.
set -e
cd "$(dirname "$0")"
if [ ! -f .env ]; then cp .env.example .env; echo "Создал .env — впиши ADMIN_PASSWORD и HERMES_API_KEY и запусти снова."; exit 1; fi
if [ ! -d .venv ]; then python3 -m venv .venv; ./.venv/bin/pip install -q -r requirements.txt; fi
exec ./.venv/bin/python -m server
