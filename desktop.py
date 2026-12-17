"""My Duet как отдельная программа: своё окно, без терминала.
Сервер работает внутри и останавливается, когда закрываешь окно."""
import os
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

if sys.stdout is None:  # запуск через pythonw, консоли нет
    sys.stdout = sys.stderr = open(os.devnull, "w")


def self_update():
    """Если папка — клон с GitHub, подтянуть обновления перед запуском.
    Без интернета или без Git просто запускаемся как есть."""
    import hashlib
    import subprocess
    if not os.path.isdir(os.path.join(HERE, ".git")):
        return
    no_window = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    req = os.path.join(HERE, "requirements.txt")
    digest = lambda: hashlib.sha256(open(req, "rb").read()).hexdigest() if os.path.exists(req) else ""
    before = digest()
    try:
        subprocess.run(["git", "pull", "--ff-only", "-q"], cwd=HERE, timeout=60,
                       creationflags=no_window, capture_output=True)
    except Exception:
        return
    if digest() != before:
        try:
            subprocess.run([sys.executable.replace("pythonw", "python"), "-m", "pip", "install", "-q", "-r", req],
                           cwd=HERE, timeout=600, creationflags=no_window, capture_output=True)
        except Exception:
            pass


def fail(text):
    log = os.path.join(HERE, "desktop-error.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            0, "My Duet не запустился.\nПодробности в файле:\n" + log, "My Duet", 0x10)
    except Exception:
        print(text)
    sys.exit(1)


self_update()

try:
    import uvicorn
    import webview
    from server import config

    url = f"http://127.0.0.1:{config.APP_PORT}"
    server = uvicorn.Server(uvicorn.Config(
        "server.main:app", host="127.0.0.1", port=config.APP_PORT, log_config=None))
    threading.Thread(target=server.run, daemon=True).start()

    for _ in range(60):  # ждём сервер до 30 секунд
        try:
            urllib.request.urlopen(url, timeout=1)
            break
        except urllib.error.HTTPError:
            break  # сервер ответил (например, страница входа)
        except Exception:
            time.sleep(0.5)
    else:
        fail("Сервер не ответил за 30 секунд. Запусти run.bat и посмотри ошибку в окне.")

    webview.create_window("My Duet", url, width=1280, height=850, min_size=(800, 600))
    webview.start(private_mode=False, storage_path=os.path.join(str(config.DATA_DIR), "window"))
    server.should_exit = True
except SystemExit:
    raise
except Exception:
    fail(traceback.format_exc())
