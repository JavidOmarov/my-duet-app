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


def _win_copy(text):
    """Копирует текст в буфер Windows напрямую (запасной путь, если в окне не сработал буфер браузера)."""
    import ctypes
    from ctypes import wintypes
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.GlobalAlloc.restype = wintypes.HGLOBAL
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalLock.restype = wintypes.LPVOID
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    data = (text + "\0").encode("utf-16-le")
    for _ in range(10):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        u32.EmptyClipboard()
        h = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        p = k32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(h)
        return bool(u32.SetClipboardData(13, h))  # CF_UNICODETEXT
    finally:
        u32.CloseClipboard()


class WindowApi:
    """То, что страница может попросить у окна: window.pywebview.api.copy_text(текст)."""

    def copy_text(self, text):
        try:
            return _win_copy(str(text)) if os.name == "nt" else False
        except Exception as exc:
            try:
                from server import runlog
                runlog.warn(f"окно: не удалось скопировать в буфер ({exc})")
            except Exception:
                pass
            return False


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

    # text_select=True: иначе pywebview запрещает выделять текст, и Ctrl+C не работает.
    webview.create_window("My Duet", url, width=1280, height=850, min_size=(800, 600),
                          text_select=True, js_api=WindowApi())
    runlog.info("окно: открываю окно My Duet")
    webview.start(private_mode=False, storage_path=os.path.join(str(config.DATA_DIR), "window"))
    runlog.info("окно: закрыто, останавливаю сервер")
    server.should_exit = True
except SystemExit:
    raise
except Exception:
    fail(traceback.format_exc())
