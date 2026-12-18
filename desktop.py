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
        return "обновление: папка не клон GitHub, пропускаю"
    no_window = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    req = os.path.join(HERE, "requirements.txt")
    digest = lambda: hashlib.sha256(open(req, "rb").read()).hexdigest() if os.path.exists(req) else ""
    before = digest()
    try:
        r = subprocess.run(["git", "pull", "--ff-only", "-q"], cwd=HERE, timeout=60,
                           creationflags=no_window, capture_output=True)
        msg = f"обновление: git pull код {r.returncode}"
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if err:
            msg += " · " + err[:300]
    except Exception as exc:
        return f"обновление: git pull не сработал ({exc})"
    if digest() != before:
        try:
            r = subprocess.run([sys.executable.replace("pythonw", "python"), "-m", "pip", "install", "-q", "-r", req],
                               cwd=HERE, timeout=600, creationflags=no_window, capture_output=True)
            msg += f"; pip install код {r.returncode}"
        except Exception as exc:
            msg += f"; pip install не сработал ({exc})"
    return msg


def fail(text):
    log = os.path.join(HERE, "desktop-error.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        from server import runlog
        runlog.error("окно: программа не запустилась:\n" + text)
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            0, "My Duet не запустился.\nПодробности в файле:\n" + log, "My Duet", 0x10)
    except Exception:
        print(text)
    sys.exit(1)


UPDATE_NOTE = self_update()

try:
    import uvicorn
    import webview
    from server import config, runlog

    runlog.info("окно: " + (UPDATE_NOTE or "обновление: нет данных"))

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
    runlog.info("окно: открываю окно My Duet")
    webview.start(private_mode=False, storage_path=os.path.join(str(config.DATA_DIR), "window"))
    runlog.info("окно: закрыто, останавливаю сервер")
    server.should_exit = True
except SystemExit:
    raise
except Exception:
    fail(traceback.format_exc())
