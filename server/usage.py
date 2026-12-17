"""Учёт расхода: сколько запросов, токенов и денег ушло на каждую модель.

Записи лежат в data/app.db (таблица usage_log), то есть только у тебя на компьютере.
Токены берутся из ответа модели. Если движок их не прислал, запрос всё равно считается,
а токены помечаются как «нет данных» — приложение их не придумывает.

Остаток бесплатных запросов OpenRouter берётся у самого OpenRouter (GET /api/v1/key,
поле free_model_daily_requests). Он общий на весь аккаунт и считает и те запросы, что Hermes
делает сам (инструменты, распознавание картинок), поэтому он точнее счётчика приложения.
"""
import datetime as dt
import json
import os
import time
from pathlib import Path

import httpx
import yaml

from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_log (
  id TEXT PRIMARY KEY,
  at REAL NOT NULL,
  day TEXT NOT NULL,
  user_id TEXT NOT NULL,
  chat_id TEXT NOT NULL DEFAULT '',
  engine_id TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'unknown',
  status TEXT NOT NULL DEFAULT 'done',
  tokens_known INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read INTEGER NOT NULL DEFAULT 0,
  cache_write INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL,
  cost_estimated INTEGER NOT NULL DEFAULT 0,
  api_equiv_usd REAL,
  api_calls INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_log(day);
CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_log(user_id, at);
CREATE TABLE IF NOT EXISTS usage_kv (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL,
  at REAL NOT NULL
);
"""

with db.tx() as _c:
    _c.executescript(SCHEMA)

OPENROUTER_FREE_PER_MINUTE = 20


def utc_day(ts: float | None = None) -> str:
    return dt.datetime.fromtimestamp(ts if ts is not None else time.time(), dt.timezone.utc).strftime("%Y-%m-%d")


def next_utc_midnight(ts: float | None = None) -> float:
    d = dt.datetime.fromtimestamp(ts if ts is not None else time.time(), dt.timezone.utc)
    return (dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc) + dt.timedelta(days=1)).timestamp()


# ------------------------------------------------------------------ Hermes: какая модель у него основная

def _hermes_dirs() -> list[Path]:
    out = []
    if config.HERMES_CONFIG_DIR:
        out.append(Path(config.HERMES_CONFIG_DIR))
    if os.environ.get("HERMES_HOME"):
        out.append(Path(os.path.expanduser(os.environ["HERMES_HOME"])))
    if os.environ.get("LOCALAPPDATA"):
        out.append(Path(os.environ["LOCALAPPDATA"]) / "hermes")
    out.append(Path.home() / ".hermes")
    return out


def hermes_default_model() -> dict:
    """Читает config.yaml Hermes (только чтение) и ищет основную модель. Пусто, если не нашёл."""
    for d in _hermes_dirs():
        p = d / "config.yaml"
        if not p.is_file():
            continue
        try:
            cfg = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            return {"model": "", "provider": "", "file": str(p), "error": "не смог прочитать config.yaml"}
        m = cfg.get("model") if isinstance(cfg, dict) else None
        model, provider = "", ""
        if isinstance(m, str):
            model = m
        elif isinstance(m, dict):
            model = str(m.get("default") or m.get("model") or m.get("name") or "")
            provider = str(m.get("provider") or "")
        if not provider and isinstance(cfg, dict) and isinstance(cfg.get("provider"), str):
            provider = cfg["provider"]
        return {"model": model, "provider": provider, "file": str(p)}
    return {"model": "", "provider": "", "file": ""}


def _hermes_env_value(name: str) -> str:
    for d in _hermes_dirs():
        p = d / ".env"
        if not p.is_file():
            continue
        try:
            for raw in p.read_text(encoding="utf-8-sig").splitlines():
                line = raw.strip()
                if line.startswith(name + "="):
                    v = line.split("=", 1)[1].strip()
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                        v = v[1:-1]
                    return v.split(" #", 1)[0].strip()
        except OSError:
            continue
    return ""


# ------------------------------------------------------------------ что за модель: платная, бесплатная, подписка

def classify(engine: dict | None, model: str = "") -> dict:
    """kind: paid | free | subscription | unknown. or_free: тратит ли дневной лимит бесплатных запросов OpenRouter."""
    from . import registry
    e = engine or {}
    prov = e.get("provider", "")
    if prov == "claude-code":
        return {"kind": "subscription", "or_free": False, "price_in": 0, "price_out": 0}
    if prov == "hermes" or not e:
        m = model or ""
        if not m:
            return {"kind": "unknown", "or_free": False, "price_in": None, "price_out": None}
        same = next((x for x in registry.engines() if x.get("model") == m and x.get("provider") != "hermes"), None)
        if m.endswith(":free"):
            return {"kind": "free", "or_free": True, "price_in": 0, "price_out": 0}
        if same:
            return {"kind": "free" if same.get("free") else "paid", "or_free": False,
                    "price_in": same.get("price_in"), "price_out": same.get("price_out")}
        return {"kind": "paid", "or_free": False, "price_in": None, "price_out": None}
    m = e.get("model", "")
    or_free = prov == "openrouter" and m.endswith(":free")
    if e.get("free"):
        return {"kind": "free", "or_free": or_free, "price_in": 0, "price_out": 0}
    return {"kind": "paid", "or_free": False, "price_in": e.get("price_in"), "price_out": e.get("price_out")}


# ------------------------------------------------------------------ разбор usage из ответа

def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def normalize(u) -> dict | None:
    """Приводит usage от разных движков к одному виду. input_tokens — весь вход, кэш включительно."""
    if not isinstance(u, dict):
        return None
    out = {"input_tokens": 0, "output_tokens": 0, "cache_read": 0, "cache_write": 0, "cost_usd": None}
    if "prompt_tokens" in u or "completion_tokens" in u:  # OpenAI / OpenRouter
        out["input_tokens"] = _int(u.get("prompt_tokens"))
        out["output_tokens"] = _int(u.get("completion_tokens"))
        det = u.get("prompt_tokens_details") or {}
        out["cache_read"] = _int(det.get("cached_tokens"))
        out["cache_write"] = _int(det.get("cache_write_tokens"))
    elif "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:  # Claude Code / Anthropic
        out["cache_read"] = _int(u.get("cache_read_input_tokens"))
        out["cache_write"] = _int(u.get("cache_creation_input_tokens"))
        out["input_tokens"] = _int(u.get("input_tokens")) + out["cache_read"] + out["cache_write"]
        out["output_tokens"] = _int(u.get("output_tokens"))
    elif "input_tokens" in u or "output_tokens" in u:  # Hermes runs / Responses
        out["input_tokens"] = _int(u.get("input_tokens"))
        out["output_tokens"] = _int(u.get("output_tokens"))
        out["cache_read"] = _int(u.get("cache_read_tokens"))
        out["cache_write"] = _int(u.get("cache_write_tokens"))
    else:
        return None
    cost = u.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        out["cost_usd"] = float(cost)
    return out


# ------------------------------------------------------------------ запись

def kv_set(key: str, value) -> None:
    db.ex("INSERT INTO usage_kv(k, v, at) VALUES (?,?,?) ON CONFLICT(k) DO UPDATE SET v = excluded.v, at = excluded.at",
          (key, json.dumps(value, ensure_ascii=False), time.time()))


def kv_get(prefix: str) -> list[dict]:
    rows = db.q("SELECT k, v, at FROM usage_kv WHERE k LIKE ? ORDER BY k", (prefix + "%",))
    out = []
    for r in rows:
        try:
            out.append({"key": r["k"][len(prefix):], "value": json.loads(r["v"]), "at": r["at"]})
        except json.JSONDecodeError:
            pass
    return out


def record(user: dict, chat: dict, engine: dict | None, status: str, info: dict | None) -> None:
    """Одна строка на один ответ. info: {"usage": {...}, "model": "...", "api_equiv_usd": x, "api_calls": n}."""
    info = info or {}
    e = engine or {}
    model = info.get("model") or e.get("model") or ""
    if e.get("provider") == "hermes" and not info.get("model"):
        model = hermes_default_model().get("model", "")
    if model == "hermes-agent":
        model = ""
    cls = classify(e, model)
    u = normalize(info.get("usage"))
    cost, estimated = None, 0
    if u and u["cost_usd"] is not None:
        cost = u["cost_usd"]
    elif u and cls["kind"] == "paid" and cls["price_in"] is not None:
        cost = (u["input_tokens"] * float(cls["price_in"] or 0) + u["output_tokens"] * float(cls["price_out"] or 0)) / 1_000_000
        estimated = 1
    elif cls["kind"] in ("free", "subscription"):
        cost = 0.0
    eq = info.get("api_equiv_usd")
    now = time.time()
    db.ex(
        "INSERT INTO usage_log(id, at, day, user_id, chat_id, engine_id, provider, model, kind, status, tokens_known, "
        "input_tokens, output_tokens, cache_read, cache_write, cost_usd, cost_estimated, api_equiv_usd, api_calls) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (db.new_id(), now, utc_day(now), user["id"], chat.get("id", ""), e.get("id", ""), e.get("provider", ""), model,
         cls["kind"], status, 1 if u else 0,
         u["input_tokens"] if u else 0, u["output_tokens"] if u else 0, u["cache_read"] if u else 0, u["cache_write"] if u else 0,
         cost, estimated, float(eq) if isinstance(eq, (int, float)) and not isinstance(eq, bool) else None,
         max(1, _int(info.get("api_calls")) or 1)),
    )


# ------------------------------------------------------------------ OpenRouter: счётчики аккаунта

def openrouter_key() -> tuple[str, str]:
    """Ключ OpenRouter только для чтения счётчиков. Возвращает (ключ, откуда взят). В браузер не уходит."""
    if config.OPENROUTER_API_KEY:
        return config.OPENROUTER_API_KEY, ".env приложения (OPENROUTER_API_KEY)"
    if config.ENGINE_MODE == "direct" and "openrouter.ai" in config.HERMES_URL and config.HERMES_API_KEY:
        return config.HERMES_API_KEY, ".env приложения (HERMES_API_KEY)"
    if config.OPENROUTER_KEY_FROM_HERMES:
        k = _hermes_env_value("OPENROUTER_API_KEY")
        if k:
            return k, "настройки Hermes (.env)"
    return "", ""


_cache: dict = {}


async def _get_json(path: str, key: str) -> tuple[int, dict]:
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(config.OPENROUTER_API_BASE + path, headers={"Authorization": f"Bearer {key}"})
        try:
            data = r.json()
        except ValueError:
            data = {}
        return r.status_code, data if isinstance(data, dict) else {}


async def openrouter_status(force: bool = False) -> dict:
    hit = _cache.get("or")
    if hit and not force and time.time() - hit[0] < 30:
        return hit[1]
    key, src = openrouter_key()
    out: dict = {"has_key": bool(key), "key_from": src, "ok": False}
    if not key:
        _cache["or"] = (time.time(), out)
        return out
    try:
        code, data = await _get_json("/key", key)
        if code == 200:
            d = data.get("data") or {}
            out["ok"] = True
            for k in ("label", "usage", "usage_daily", "usage_weekly", "usage_monthly", "limit", "limit_remaining",
                      "limit_reset", "is_free_tier"):
                out[k] = d.get(k)
            fm = d.get("free_model_daily_requests")
            if isinstance(fm, dict):
                out["free_daily"] = {"limit": fm.get("limit"), "remaining": fm.get("remaining"), "used": fm.get("used"),
                                     "source": "openrouter"}
        else:
            out["error"] = f"OpenRouter ответил {code}" + (" — ключ не подходит" if code in (401, 403) else "")
    except Exception as exc:
        out["error"] = "OpenRouter не ответил: " + str(exc)[:150]
    if config.OPENROUTER_MANAGEMENT_KEY:
        try:
            code, data = await _get_json("/credits", config.OPENROUTER_MANAGEMENT_KEY)
            d = data.get("data") or {}
            if code == 200 and "total_credits" in d:
                out["credits"] = {"total": d.get("total_credits"), "used": d.get("total_usage"),
                                  "balance": (d.get("total_credits") or 0) - (d.get("total_usage") or 0)}
            else:
                out["credits_error"] = f"OpenRouter ответил {code} на запрос баланса — нужен ключ управления (management key)."
        except Exception as exc:
            out["credits_error"] = "Баланс не получен: " + str(exc)[:150]
    _cache["or"] = (time.time(), out)
    return out


# ------------------------------------------------------------------ сводка для вкладки «Расход»

PERIODS = {"today": None, "7d": 7, "30d": 30, "all": 0}


def summary(user: dict, period: str, everyone: bool) -> dict:
    from . import registry
    now = time.time()
    today = utc_day(now)
    where, args = [], []
    if not everyone:
        where.append("user_id = ?")
        args.append(user["id"])
    days = PERIODS.get(period, None)
    if period == "today" or period not in PERIODS:
        where.append("day = ?")
        args.append(today)
    elif days:
        where.append("day >= ?")
        args.append(utc_day(now - (days - 1) * 86400))
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    rows = db.q(
        "SELECT engine_id, provider, model, kind, "
        "SUM(CASE WHEN status != 'error' THEN 1 ELSE 0 END) AS requests, "
        "SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS errors, "
        "SUM(tokens_known) AS tokens_known, SUM(CASE WHEN tokens_known = 0 AND status != 'error' THEN 1 ELSE 0 END) AS tokens_unknown, "
        "SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, SUM(cache_read) AS cache_read, "
        "SUM(CASE WHEN cost_estimated = 0 THEN COALESCE(cost_usd, 0) ELSE 0 END) AS cost_usd, "
        "SUM(CASE WHEN cost_estimated = 1 THEN cost_usd ELSE 0 END) AS cost_est_usd, "
        "SUM(CASE WHEN kind = 'paid' AND tokens_known = 0 AND status != 'error' THEN 1 ELSE 0 END) AS cost_unknown, "
        "SUM(COALESCE(api_equiv_usd, 0)) AS api_equiv_usd, SUM(api_calls) AS api_calls, MAX(at) AS last_at "
        f"FROM usage_log {sql_where} GROUP BY engine_id, model, kind ORDER BY last_at DESC",
        tuple(args),
    )
    today_args = [today] + ([] if everyone else [user["id"]])
    today_user = "" if everyone else " AND user_id = ?"
    per_today = {(r["engine_id"], r["model"]): r["n"] for r in db.q(
        f"SELECT engine_id, model, COUNT(*) AS n FROM usage_log WHERE day = ? AND status != 'error'{today_user} GROUP BY engine_id, model",
        tuple(today_args))}
    labels = {e["id"]: e for e in registry.engines()}
    hd = hermes_default_model()
    models = []
    for r in rows:
        e = labels.get(r["engine_id"])
        label = e["label"] if e else (r["engine_id"] or "Модель Hermes по умолчанию")
        if r["provider"] == "hermes" or (e and e.get("provider") == "hermes"):
            label = "Hermes по умолчанию" + (f" ({r['model']})" if r["model"] else "")
        models.append(dict(r, label=label, today_requests=per_today.get((r["engine_id"], r["model"]), 0),
                           or_free=r["kind"] == "free" and (r["model"] or "").endswith(":free")))
    # Бесплатные OpenRouter за сегодня и за последнюю минуту, по подсчёту приложения (все пользователи — лимит общий).
    or_free_today = db.q1(
        "SELECT COUNT(*) AS n FROM usage_log WHERE day = ? AND status != 'error' AND kind = 'free' AND model LIKE '%:free'", (today,))["n"]
    or_free_minute = db.q1(
        "SELECT COUNT(*) AS n FROM usage_log WHERE at >= ? AND status != 'error' AND kind = 'free' AND model LIKE '%:free'", (now - 60,))["n"]
    return {
        "period": period if period in PERIODS else "today",
        "everyone": everyone,
        "now": now,
        "day_utc": today,
        "reset_at": next_utc_midnight(now),
        "models": models,
        "or_free_app_today": or_free_today,
        "or_free_app_minute": or_free_minute,
        "or_free_per_minute": OPENROUTER_FREE_PER_MINUTE,
        "hermes_default": {"model": hd.get("model", ""), "found": bool(hd.get("file"))},
        "claude_limits": [dict(x["value"], type=x["key"], seen_at=x["at"]) for x in kv_get("cc_rate_limit:")
                          if isinstance(x["value"], dict)],
        "or_last_429": next((dict(x["value"], seen_at=x["at"]) for x in kv_get("or_429") if isinstance(x["value"], dict)), None),
    }
