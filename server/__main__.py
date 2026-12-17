"""Запуск: python -m server"""
import os
import threading
import webbrowser

import uvicorn

from . import config

if __name__ == "__main__":
    url = f"http://{'127.0.0.1' if config.APP_HOST in ('0.0.0.0', '::') else config.APP_HOST}:{config.APP_PORT}"
    print(f"My Duet: {url}  (набор агентов: {config.MYDUET_DIR})")
    print("Не закрывай это окно, пока пользуешься приложением. Остановить: Ctrl+C.")
    if os.environ.get("OPEN_BROWSER", "").lower() in ("1", "true", "yes"):
        threading.Timer(2.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("server.main:app", host=config.APP_HOST, port=config.APP_PORT, log_level="info")
