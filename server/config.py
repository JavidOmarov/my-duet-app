"""Настройки приложения. Всё берётся из файла .env рядом с приложением или из переменных окружения."""
import os
import secrets
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            for sep in (" #", "\t#"):  # комментарий в конце строки
                if sep in value:
                    value = value.split(sep, 1)[0].rstrip()
        os.environ.setdefault(key, value)


_load_env_file(Path(os.environ.get("APP_ENV_FILE", APP_DIR / ".env")))


def _path(name: str, default: str) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(os.environ.get(name, default))))
    if not p.is_absolute():
        p = (APP_DIR / p).resolve()
    return p


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "да")


# Где приложение слушает. 127.0.0.1 = только этот компьютер (безопасно по умолчанию).
APP_HOST = os.environ.get("APP_HOST", "127.0.0.1")
APP_PORT = int(os.environ.get("APP_PORT", "3000"))
# true, когда приложение открыто через https (Cloudflare Tunnel, Caddy): cookie станет Secure.
COOKIE_SECURE = _bool("COOKIE_SECURE", False)

DATA_DIR = _path("DATA_DIR", "./data")
def _find_myduet() -> Path:
    """Папка набора агентов (в ней лежит registry.json).

    «Извлечь всё» в Windows часто делает вложенную папку: my-duet\\my-duet. Поэтому, если в
    указанной папке нет registry.json, ищем его на уровень глубже. Если MYDUET_DIR не задан,
    проверяем ещё обычные места рядом с приложением (и для вложенной my-duet-app\\my-duet-app).
    """
    given = _path("MYDUET_DIR", "../my-duet")
    starts = [given]
    if not os.environ.get("MYDUET_DIR"):
        for base in (APP_DIR.parent, APP_DIR.parent.parent):
            starts.append(base / "my-duet")
    for start in starts:
        if (start / "registry.json").is_file():
            return start
        if start.is_dir():
            subs = sorted(d for d in start.iterdir() if d.is_dir() and not d.name.startswith("."))
            subs.sort(key=lambda d: d.name != start.name)  # сначала my-duet\\my-duet
            for d in subs:
                if (d / "registry.json").is_file():
                    return d
    return given


MYDUET_DIR = _find_myduet()

# Первый вход. Админ создаётся при первом запуске, если в базе ещё нет пользователей.
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

# Движок Hermes (его встроенный API-сервер, `hermes gateway`).
HERMES_URL = os.environ.get("HERMES_URL", "http://127.0.0.1:8642").rstrip("/")
HERMES_API_KEY = os.environ.get("HERMES_API_KEY", "")
# hermes — обычный режим. direct — запасной: любой OpenAI-совместимый адрес (например OpenRouter)
# без Hermes, то есть без инструментов, памяти и подагентов.
ENGINE_MODE = os.environ.get("ENGINE_MODE", "hermes").strip().lower()
HERMES_TIMEOUT = float(os.environ.get("HERMES_TIMEOUT", "900"))
# false (по умолчанию) — Hermes берёт переписку чата из приложения: все сообщения, описания фото и список
# инструментов, которые он запускал (без их огромного вывода). Запрос маленький, ответы быстрее.
# true — Hermes ведёт историю каждого чата у себя целиком, с выводом инструментов: запрос растёт до сотен тысяч токенов.
HERMES_SEND_SESSION_ID = _bool("HERMES_SEND_SESSION_ID", False)
# Имена провайдеров в Hermes, если отличаются от имён в config/engine.yaml. Формат: openrouter=openrouter,nvidia=nvidia
HERMES_PROVIDER_MAP = dict(
    pair.split("=", 1) for pair in os.environ.get("HERMES_PROVIDER_MAP", "").split(",") if "=" in pair
)
# Куда «Отправить навыки в Hermes» копирует папку skills/. Пусто — кнопка выключена.
HERMES_SKILLS_DIR = os.path.expandvars(os.path.expanduser(os.environ.get("HERMES_SKILLS_DIR", "").strip()))

# Вкладка «Расход». Ключ OpenRouter нужен только чтобы спросить у OpenRouter счётчики: сколько бесплатных
# запросов осталось сегодня и сколько потрачено денег. Пусто — приложение попробует взять OPENROUTER_API_KEY
# из .env самого Hermes (только чтение). Ключ никуда, кроме openrouter.ai, не уходит и в браузер не попадает.
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_KEY_FROM_HERMES = _bool("OPENROUTER_KEY_FROM_HERMES", True)
# Ключ управления (management key) OpenRouter — по желанию, только для остатка баланса на аккаунте.
OPENROUTER_MANAGEMENT_KEY = os.environ.get("OPENROUTER_MANAGEMENT_KEY", "").strip()
OPENROUTER_API_BASE = os.environ.get("OPENROUTER_API_BASE", "https://openrouter.ai/api/v1").rstrip("/")
# Папка настроек Hermes (где config.yaml и .env). Пусто — ищем в %LOCALAPPDATA%\hermes и ~/.hermes.
HERMES_CONFIG_DIR = os.path.expandvars(os.path.expanduser(os.environ.get("HERMES_CONFIG_DIR", "").strip()))

# Claude Code по подписке. Работает только на том компьютере, где ты сам вошёл в Claude Code.
CLAUDE_CODE_ENABLED = _bool("CLAUDE_CODE_ENABLED", False)
CLAUDE_CODE_BIN = os.path.expandvars(os.environ.get("CLAUDE_CODE_BIN", "claude").strip() or "claude")
CLAUDE_CODE_PERMISSION_MODE = os.environ.get("CLAUDE_CODE_PERMISSION_MODE", "default")
CLAUDE_CODE_ALLOWED_TOOLS = os.environ.get("CLAUDE_CODE_ALLOWED_TOOLS", "Read,Glob,Grep,WebSearch,WebFetch")
CLAUDE_CODE_NO_PROMPTS = _bool("CLAUDE_CODE_NO_PROMPTS", True)
CLAUDE_CODE_TIMEOUT = float(os.environ.get("CLAUDE_CODE_TIMEOUT", "1800"))

# Сколько текста из файлов проекта класть прямо в запрос (символов). Остальное ИИ читает сам по пути.
PROJECT_CONTEXT_CHARS = int(os.environ.get("PROJECT_CONTEXT_CHARS", "120000"))
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "25"))

DATA_DIR.mkdir(parents=True, exist_ok=True)
(DATA_DIR / "projects").mkdir(exist_ok=True)
(DATA_DIR / "uploads").mkdir(exist_ok=True)
(DATA_DIR / "claude-code").mkdir(exist_ok=True)

_secret_file = DATA_DIR / "secret.key"
if not _secret_file.exists():
    _secret_file.write_text(secrets.token_hex(32), encoding="utf-8")
    try:
        os.chmod(_secret_file, 0o600)
    except OSError:
        pass
SECRET = _secret_file.read_text(encoding="utf-8").strip()
