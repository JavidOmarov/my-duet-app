"""Журнал работы (логи): что делал каждый ответ, по шагам и со временем.

Файл: logs/my-duet.log в папке приложения (меняется через LOG_DIR). Когда файл дорастает до
LOG_MAX_MB, он становится my-duet.log.1, и так до LOG_FILES старых файлов.

У каждого ответа свой номер (run), например [r3f9a2c]. По нему видно все строки одного ответа:
какой движок и модель, когда ушёл запрос, когда пришло первое слово, каждый инструмент с
началом и концом, тишина без новостей, ошибки, таймауты и итог.

Текст переписки в журнал не пишется: только длины и короткие подписи шагов.
Ключи, токены и пароли вырезаются (см. redact).
"""
import logging
import logging.handlers
import os
import re
import secrets
import time
from pathlib import Path

from . import config

LOG_DIR = Path(config._path("LOG_DIR", "./logs"))
LOG_FILE = LOG_DIR / "my-duet.log"
LOG_MAX_MB = float(os.environ.get("LOG_MAX_MB", "2"))
LOG_FILES = int(os.environ.get("LOG_FILES", "5"))
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
# Через сколько секунд без новостей от движка писать предупреждение «тишина».
STALL_WARN_SEC = float(os.environ.get("STALL_WARN_SEC", "60"))
# Как часто сообщать окну «ещё работаю» (секунды).
HEARTBEAT_SEC = float(os.environ.get("HEARTBEAT_SEC", "5"))

log = logging.getLogger("myduet")
_ready = False

# ------------------------------------------------------------------ вырезаем секреты

_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{6,}"), r"\1***"),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),  # логин:пароль в адресе
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{10,}"), "gh***"),
    (re.compile(r"\bEAA[A-Za-z0-9]{20,}"), "EAA***"),  # токен Meta
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "AIza***"),  # ключ Google
    (re.compile(r"(?i)\b([a-z_]*(?:api[_-]?key|password|passwd|secret|token|authorization))(?![a-z])(\"?\s*[:=]\s*\"?)([^\s\"',;&]{3,})"),
     r"\1\2***"),
    (re.compile(r"(?i)([?&](?:key|token|access_token|api_key|password)=)[^&\s]+"), r"\1***"),
]
_SECRET_ENV = ("HERMES_API_KEY", "OPENROUTER_API_KEY", "OPENROUTER_MANAGEMENT_KEY", "ADMIN_PASSWORD",
               "GMAIL_APP_PASSWORD", "META_ACCESS_TOKEN", "ANTHROPIC_API_KEY", "GOOGLE_CALENDAR_ICS")


def _secret_values() -> list[str]:
    vals = []
    for name in _SECRET_ENV:
        v = (os.environ.get(name) or "").strip()
        if len(v) >= 6:
            vals.append(v)
    try:
        vals.append(config.SECRET)
    except Exception:
        pass
    return sorted(set(vals), key=len, reverse=True)


def redact(text) -> str:
    s = str(text)
    for v in _secret_values():
        if v in s:
            s = s.replace(v, "***")
    for rx, rep in _PATTERNS:
        s = rx.sub(rep, s)
    return s


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg, record.args = redact(msg), None
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


def setup() -> None:
    """Подключает файл журнала. Можно вызывать много раз — подключится один раз."""
    global _ready
    if _ready:
        return
    _ready = True
    log.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
    log.propagate = False
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=int(LOG_MAX_MB * 1024 * 1024),
                                                  backupCount=LOG_FILES, encoding="utf-8", delay=True)
    except OSError:
        return  # журнал не должен мешать работе приложения
    fh.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    fh.addFilter(_RedactFilter())
    log.addHandler(fh)
    # Ошибки самого веб-сервера (например, упавший запрос) — в тот же файл.
    for name in ("uvicorn.error", "asyncio"):
        lg = logging.getLogger(name)
        lg.addHandler(fh)
        if lg.level == logging.NOTSET or lg.level > logging.WARNING:
            lg.setLevel(logging.WARNING)


def info(msg: str) -> None:
    setup()
    log.info(msg)


def warn(msg: str) -> None:
    setup()
    log.warning(msg)


def error(msg: str, exc: bool = False) -> None:
    setup()
    log.error(msg, exc_info=exc)


def _short(v, n: int = 200) -> str:
    s = str(v if v is not None else "").replace("\r", " ").replace("\n", " ⏎ ")
    return s if len(s) <= n else s[:n] + "…"


def fmt_sec(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


# ------------------------------------------------------------------ один ответ

class RunLog:
    """Шаги одного ответа. Каждая строка в файле начинается с номера ответа [rXXXXXX]."""

    def __init__(self, chat_id: str, msg_id: str, user: dict | None, engine: dict | None):
        setup()
        self.id = "r" + secrets.token_hex(3)
        self.chat_id, self.msg_id = chat_id, msg_id
        self.t0 = time.monotonic()
        self.last_event = self.t0
        self.step_name, self.step_t0 = "запрос отправлен", self.t0
        self.chars = 0
        self.first_token_at = None
        self.tools = 0
        self.keepalives = 0
        self.thought_chars = 0
        self.warned_at = 0.0
        self.finished = False
        eng = engine or {}
        self.engine_label = f"{eng.get('provider', '?')}/{eng.get('model') or eng.get('id') or 'по умолчанию'}"
        who = (user or {}).get("username", "?")
        self.line(f"СТАРТ ответа: чат={chat_id} сообщение={msg_id} пользователь={who} движок={self.engine_label}")

    # -- запись
    def line(self, msg: str, level: int = logging.INFO) -> None:
        log.log(level, f"[{self.id}] +{self.elapsed():7.1f}s {msg}")

    def note(self, msg: str, level: int = logging.INFO) -> None:
        """Внутренний шаг движка (HTTP-ответ, pid процесса, stderr...). Считается признаком жизни."""
        self.last_event = time.monotonic()
        self.line(_short(msg, 400), level)

    def alive(self) -> None:
        """Пинг от движка без содержания (keepalive). Не пишем в файл каждый раз, только считаем."""
        self.keepalives += 1
        self.last_event = time.monotonic()

    def thinking(self, n: int) -> None:
        """Модель рассуждает (reasoning): текста ответа ещё нет, но она работает."""
        self.last_event = time.monotonic()
        self.thought_chars += n
        if self.first_token_at is None and not self.step_name.startswith("думает"):
            self.set_step("думает (рассуждение модели)")

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def idle(self) -> float:
        return time.monotonic() - self.last_event

    def set_step(self, name: str, detail: str = "") -> None:
        now = time.monotonic()
        prev, took = self.step_name, now - self.step_t0
        self.step_name, self.step_t0 = name, now
        self.line(f"шаг «{_short(name, 60)}»" + (f": {_short(detail)}" if detail else "")
                  + f" (предыдущий «{_short(prev, 60)}» занял {took:.1f}s)")

    # -- события движка (те же, что идут в окно)
    def event(self, ev: dict) -> None:
        t = ev.get("type")
        self.last_event = time.monotonic()
        if t == "delta":
            if self.first_token_at is None:
                self.first_token_at = self.elapsed()
                self.line(f"первые слова ответа через {self.first_token_at:.1f}s")
                if self.step_name not in ("пишет ответ",):
                    self.set_step("пишет ответ")
            self.chars += len(ev.get("text") or "")
        elif t == "tool":
            name, detail = ev.get("name") or "инструмент", ev.get("detail") or ""
            if detail in ("completed", "done", "finished", "success"):
                self.line(f"инструмент «{_short(name, 60)}» закончил ({time.monotonic() - self.step_t0:.1f}s)")
                return
            self.tools += 1
            self.set_step(name, detail)
        elif t == "session":
            self.line("сессия Claude Code: " + _short(ev.get("cc_session_id"), 60))
        elif t == "usage":
            u = ev.get("usage") or {}
            keys = ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens", "cache_read_input_tokens", "cost")
            parts = [f"{k}={u[k]}" for k in keys if isinstance(u, dict) and u.get(k) is not None]
            self.line(f"расход: модель={ev.get('model') or '?'} " + " ".join(parts))
        elif t == "rate_limited":
            self.line(f"отказ 429 (лимит): {_short(ev.get('info'))}", logging.WARNING)
        elif t == "cc_rate_limit":
            info = ev.get("info") or {}
            self.line(f"лимит подписки: {info.get('rateLimitType')} статус={info.get('status')} загрузка={info.get('utilization')}")
        elif t == "error":
            self.line("ОШИБКА движка: " + _short(ev.get("message"), 600), logging.ERROR)

    # -- для окна и сторожа
    def snapshot(self) -> dict:
        return {"type": "heartbeat", "run_id": self.id, "elapsed": round(self.elapsed(), 1),
                "step": self.step_name, "step_elapsed": round(time.monotonic() - self.step_t0, 1),
                "idle": round(self.idle(), 1), "chars": self.chars, "thought": self.thought_chars, "tools": self.tools}

    def check_stall(self) -> None:
        """Раз в STALL_WARN_SEC тишины пишем предупреждение: так видно, где именно повис ответ."""
        idle = self.idle()
        if idle >= STALL_WARN_SEC and time.monotonic() - self.warned_at >= STALL_WARN_SEC:
            self.warned_at = time.monotonic()
            self.line(f"ТИШИНА {fmt_sec(idle)}: от движка нет новостей. Текущий шаг «{_short(self.step_name, 60)}» "
                      f"идёт {fmt_sec(time.monotonic() - self.step_t0)}; пингов от движка: {self.keepalives}; "
                      f"написано символов: {self.chars}; рассуждений: {self.thought_chars}", logging.WARNING)

    def finish(self, status: str, err: str = "") -> None:
        if self.finished:
            return
        self.finished = True
        lvl = logging.INFO if status == "done" else logging.WARNING if status == "stopped" else logging.ERROR
        self.line(f"КОНЕЦ: статус={status} за {self.elapsed():.1f}s; символов={self.chars}; рассуждений={self.thought_chars}; шагов={self.tools}; "
                  f"первые слова={'%.1fs' % self.first_token_at if self.first_token_at is not None else 'не пришли'}; "
                  f"последний шаг «{_short(self.step_name, 60)}»" + (f"; ошибка: {_short(err, 400)}" if err else ""), lvl)


class _NoTrace:
    """Пустой журнал, когда движок вызывают без него (например, из тестов)."""
    def note(self, *a, **k): pass
    def alive(self): pass
    def thinking(self, n): pass
    def line(self, *a, **k): pass


NO_TRACE = _NoTrace()


# ------------------------------------------------------------------ чтение журнала (для админки)

def _files() -> list[Path]:
    out = [LOG_FILE] if LOG_FILE.exists() else []
    for i in range(1, LOG_FILES + 1):
        p = Path(f"{LOG_FILE}.{i}")
        if p.exists():
            out.append(p)
    return out  # от нового к старому


def tail(lines: int = 400, run: str = "", msg: str = "", level: str = "") -> dict:
    """Последние строки журнала. run — только этот ответ; msg — ответ по id сообщения; level=warn — только проблемы."""
    lines = max(20, min(int(lines or 400), 5000))
    collected: list[str] = []
    runs: set[str] = set()
    for p in _files():
        try:
            text = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        collected = text + collected
        if not (run or msg) and len(collected) >= lines * 4:
            break
    if msg:
        for ln in collected:
            if f"сообщение={msg} " in ln:
                m = re.search(r"\[(r[0-9a-f]{6})\]", ln)
                if m:
                    runs.add(m.group(1))
    if run:
        runs.add(run)
    if runs:
        collected = [ln for ln in collected if any(f"[{r}]" in ln for r in runs)]
    elif msg:
        collected = []
    if level == "warn":
        collected = [ln for ln in collected if " WARNING " in ln or " ERROR " in ln or "Traceback" in ln]
    return {"file": str(LOG_FILE), "dir": str(LOG_DIR), "runs": sorted(runs), "text": "\n".join(collected[-lines:])}
