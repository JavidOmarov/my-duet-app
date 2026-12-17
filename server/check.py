"""Проверка установки: python -m server.check
Показывает по шагам, что работает, а что нет, и что сделать.
"""
import json
import shutil
import subprocess
import sys

import httpx

from . import config, engines

ok_all = True


def line(ok, title, hint=""):
    global ok_all
    ok_all = ok_all and ok
    print(("[OK]   " if ok else "[НЕТ]  ") + title)
    if hint and not ok:
        print("       → " + hint)


def main():
    print("Проверка My Duet\n")
    line(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}", "Нужен Python 3.11 или новее с python.org")
    line(bool(config.ADMIN_PASSWORD) and len(config.ADMIN_PASSWORD) >= 8 or (config.DATA_DIR / "app.db").exists(),
         "Пароль админа в .env", "Впиши ADMIN_PASSWORD (от 8 символов) в файл .env")
    reg = config.MYDUET_DIR / "registry.json"
    if reg.exists():
        data = json.loads(reg.read_text(encoding="utf-8"))
        line(True, f"Набор агентов: {config.MYDUET_DIR} ({len(data.get('agents', []))} агентов, {len(data.get('skills', []))} навыков)")
    else:
        line(False, f"Набор агентов не найден: {config.MYDUET_DIR}",
             "Распакуй my-duet.zip рядом с папкой my-duet-app или впиши в MYDUET_DIR в .env папку, где лежит registry.json")

    # Hermes
    try:
        r = httpx.get(f"{config.HERMES_URL}/health", timeout=5)
        line(r.status_code == 200, f"Hermes отвечает: {config.HERMES_URL}", "Запусти Hermes: hermes gateway start")
        if config.ENGINE_MODE == "hermes":
            h = {"Authorization": f"Bearer {config.HERMES_API_KEY}"} if config.HERMES_API_KEY else {}
            r2 = httpx.get(f"{config.HERMES_URL}/v1/models", headers=h, timeout=5)
            line(r2.status_code == 200, "Ключ Hermes подходит",
                 "HERMES_API_KEY в .env приложения должен совпадать с API_SERVER_KEY в %LOCALAPPDATA%\\hermes\\.env")
    except Exception:
        line(False, f"Hermes не отвечает по адресу {config.HERMES_URL}",
             "В %LOCALAPPDATA%\\hermes\\.env нужны API_SERVER_ENABLED=true и API_SERVER_KEY=..., затем hermes gateway restart")

    # Claude Code
    if config.CLAUDE_CODE_ENABLED:
        b = engines.claude_bin()
        if not b:
            line(False, "Claude Code не найден", "Установи: в PowerShell irm https://claude.ai/install.ps1 | iex, потом открой новое окно")
        else:
            try:
                v = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
            except Exception as exc:
                v = f"ошибка: {exc}"
            line(True, f"Claude Code: {b} ({v})")
            print("       Вход проверяется так: открой терминал, набери claude и убедись, что он не просит войти.")
    else:
        print("[--]   Claude Code выключен (CLAUDE_CODE_ENABLED=false). Это нормально, если он не нужен.")

    print("\nВсё готово, запускай run.bat" if ok_all else "\nИсправь пункты с [НЕТ] и запусти проверку ещё раз.")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
