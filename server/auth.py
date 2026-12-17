"""Вход по логину и паролю, сессии в cookie. Пароли хранятся как scrypt-хэш."""
import base64
import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException, Request

from . import config, db

COOKIE = "myduet_session"
SESSION_DAYS = 30
_failed: dict[str, list[float]] = {}


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(pw: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def ensure_admin() -> str | None:
    """Создаёт первого админа из ADMIN_USER / ADMIN_PASSWORD. Возвращает текст предупреждения или None."""
    if db.q1("SELECT id FROM users LIMIT 1"):
        return None
    if not config.ADMIN_PASSWORD or len(config.ADMIN_PASSWORD) < 8:
        return "В .env нет ADMIN_PASSWORD (не короче 8 символов). Впиши его и перезапусти приложение."
    db.ex(
        "INSERT INTO users(id, username, pw_hash, role, created_at) VALUES (?,?,?,?,?)",
        (db.new_id(), config.ADMIN_USER.strip().lower(), hash_password(config.ADMIN_PASSWORD), "admin", db.now()),
    )
    return None


def too_many_attempts(key: str) -> bool:
    now = time.time()
    attempts = [t for t in _failed.get(key, []) if now - t < 600]
    _failed[key] = attempts
    return len(attempts) >= 8


def note_failure(key: str) -> None:
    _failed.setdefault(key, []).append(time.time())


def create_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    db.ex("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
    db.ex(
        "INSERT INTO sessions(token, user_id, expires_at) VALUES (?,?,?)",
        (_digest(token), user_id, time.time() + SESSION_DAYS * 86400),
    )
    return token


def _digest(token: str) -> str:
    return hmac.new(config.SECRET.encode(), token.encode(), hashlib.sha256).hexdigest()


def drop_session(token: str) -> None:
    db.ex("DELETE FROM sessions WHERE token = ?", (_digest(token),))


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Нужно войти")
    row = db.q1(
        "SELECT u.id, u.username, u.role FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ? AND s.expires_at > ?",
        (_digest(token), time.time()),
    )
    if not row:
        raise HTTPException(401, "Нужно войти")
    # Защита от подделки запросов с чужих сайтов: все изменения идут только из нашего интерфейса.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-myduet") != "1":
        raise HTTPException(403, "Запрос не из приложения")
    return row


def admin_user(request: Request) -> dict:
    user = current_user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "Только для админа")
    return user
