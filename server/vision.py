"""Запасные модели для картинок.

Картинки из чата читает не основная модель, а «модель для картинок» Hermes (auxiliary.vision в его config.yaml).
Бесплатная модель NVIDIA там иногда отвечает 503 («content safety screening is temporarily unavailable») или 429.
Hermes умеет сам переходить на запасные модели, если в config.yaml есть auxiliary.vision.fallback_chain.
Этот модуль:
  1) при запуске приложения дописывает в config.yaml Hermes список запасных бесплатных моделей для картинок
     (с копией старого файла рядом, комментарии и всё остальное в файле не трогает);
  2) после каждого ответа с картинкой достаёт из журнала Hermes (logs/agent.log) строки про картинки:
     ошибка основной модели, переход на запасную, «все запасные кончились», и кладёт их в журнал ответа.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import shutil
import time
from pathlib import Path

import httpx
import yaml

from . import config, runlog

MARK = "# my-duet: запасные модели для картинок (приложение обновляет этот список само)"
# Порядок важен: Hermes пробует их сверху вниз. Все бесплатные, все принимают картинки.
DEFAULT_MODELS = [
    "google/gemma-4-31b-it:free",
    "inclusionai/ling-3.0-flash-vl:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "meta-llama/llama-3.2-11b-vision-instruct:free",
]
MAX_FALLBACKS = 3
KEEP_BACKUPS = 3

LAST: dict = {"status": "ещё не проверял", "ok": None, "at": 0}


def _bool_env(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on", "да")


def auto_enabled() -> bool:
    return _bool_env("VISION_FALLBACK_AUTO", True)


def preferred_models() -> list[str]:
    """Только бесплатные (:free): платные модели в запасные не попадают, даже если вписаны в .env."""
    raw = os.environ.get("VISION_FALLBACK_MODELS", "").strip()
    models = [m.strip() for m in raw.split(",") if m.strip()] if raw else list(DEFAULT_MODELS)
    return [m for m in models if m.endswith(":free")]


# ------------------------------------------------------------------ где Hermes

def hermes_dirs() -> list[Path]:
    from .usage import _hermes_dirs
    return _hermes_dirs()


def hermes_config_path() -> Path | None:
    for d in hermes_dirs():
        p = d / "config.yaml"
        if p.is_file():
            return p
    return None


def _openrouter_key_present() -> bool:
    from .usage import _hermes_env_value
    return bool(config.OPENROUTER_API_KEY or _hermes_env_value("OPENROUTER_API_KEY"))


def read_vision_config(path: Path) -> dict:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    aux = cfg.get("auxiliary") if isinstance(cfg, dict) else None
    vis = aux.get("vision") if isinstance(aux, dict) else None
    return vis if isinstance(vis, dict) else {}


# ------------------------------------------------------------------ какие модели есть сейчас

async def free_vision_models(timeout: float = 10) -> list[str] | None:
    """Бесплатные модели OpenRouter, которые принимают картинки. None — список не получил (нет сети и т. п.)."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{config.OPENROUTER_API_BASE}/models")
            if r.status_code != 200:
                return None
            data = r.json().get("data") or []
    except Exception:
        return None
    out = []
    for m in data:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "")
        arch = m.get("architecture") or {}
        ins = arch.get("input_modalities") or []
        outs = arch.get("output_modalities") or ["text"]
        if mid.endswith(":free") and "image" in ins and "text" in outs:
            out.append(mid)
    return out


def pick_fallbacks(primary: str, available: list[str] | None) -> list[str]:
    """Сначала проверенные любимые модели, потом другие бесплатные с картинками. Без основной модели."""
    prim = (primary or "").strip()
    pref = [m for m in preferred_models() if m != prim]
    if available is None:  # список OpenRouter не получили: берём свой список как есть
        return pref[:MAX_FALLBACKS]
    avail = [m for m in available if m != prim and m.endswith(":free")]
    chosen = [m for m in pref if m in avail]
    for m in avail:
        if len(chosen) >= MAX_FALLBACKS:
            break
        if m not in chosen:
            chosen.append(m)
    return chosen[:MAX_FALLBACKS]


# ------------------------------------------------------------------ правка config.yaml без потери комментариев

def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_blank_or_comment(line: str) -> bool:
    s = line.strip()
    return not s or s.startswith("#")


def _block_end(lines: list[str], start: int, parent_indent: int) -> int:
    """Индекс строки сразу после блока, который начинается за строкой start (дети глубже parent_indent)."""
    last_content = start
    i = start + 1
    while i < len(lines):
        ln = lines[i]
        if _is_blank_or_comment(ln):
            i += 1
            continue
        if _indent(ln) <= parent_indent:
            break
        last_content = i
        i += 1
    return last_content + 1


def _key_line(lines: list[str], lo: int, hi: int, key: str, indent: int | None) -> int:
    rx = re.compile(r"^( *)" + re.escape(key) + r":(\s*(#.*)?)?$")
    for i in range(lo, hi):
        m = rx.match(lines[i].rstrip("\r\n"))
        if m and (indent is None or len(m.group(1)) == indent):
            return i
    return -1


def _child_indent(lines: list[str], lo: int, hi: int, default: int) -> int:
    for i in range(lo, hi):
        if not _is_blank_or_comment(lines[i]):
            return _indent(lines[i])
    return default


def _chain_lines(indent: int, provider: str, models: list[str], nl: str) -> list[str]:
    pad = " " * indent
    out = [pad + MARK + nl, pad + "fallback_chain:" + nl]
    for m in models:
        out.append(f"{pad}  - provider: {provider}{nl}")
        out.append(f"{pad}    model: {m}{nl}")
    return out


def edit_config_text(text: str, provider: str, models: list[str]) -> tuple[str, str]:
    """Возвращает (новый текст, что сделано). Новый текст пустой — менять нельзя или не нужно (причина во втором)."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += nl
    aux_i = _key_line(lines, 0, len(lines), "auxiliary", 0)
    if aux_i < 0:
        if re.search(r"^auxiliary\s*:", text, re.M):
            return "", "в config.yaml блок auxiliary записан в одну строку, не трогаю его"
        add = [nl, "auxiliary:" + nl, "  vision:" + nl] + _chain_lines(4, provider, models, nl)
        return "".join(lines + add), "добавил блок auxiliary.vision с запасными моделями"
    aux_end = _block_end(lines, aux_i, 0)
    ci = _child_indent(lines, aux_i + 1, aux_end, 2)
    vis_i = _key_line(lines, aux_i + 1, aux_end, "vision", ci)
    if vis_i < 0:
        if re.search(r"^ {%d}vision\s*:" % ci, "".join(lines[aux_i + 1:aux_end]), re.M):
            return "", "в config.yaml блок auxiliary.vision записан в одну строку, не трогаю его"
        add = [" " * ci + "vision:" + nl] + _chain_lines(ci * 2, provider, models, nl)
        return "".join(lines[:aux_end] + add + lines[aux_end:]), "добавил auxiliary.vision с запасными моделями"
    vis_end = _block_end(lines, vis_i, ci)
    vi = _child_indent(lines, vis_i + 1, vis_end, ci * 2)
    if vi <= ci:
        vi = ci * 2
    fc_i = _key_line(lines, vis_i + 1, vis_end, "fallback_chain", vi)
    if fc_i >= 0:
        ours = fc_i > 0 and lines[fc_i - 1].strip() == MARK
        if not ours:
            return "", "в config.yaml уже есть свой список fallback_chain для картинок, его не трогаю"
        # конец списка: элементы «- » могут стоять на том же отступе, что и сам ключ
        j = fc_i + 1
        last = fc_i
        while j < len(lines):
            ln = lines[j]
            if _is_blank_or_comment(ln):
                j += 1
                continue
            if _indent(ln) > vi or (_indent(ln) == vi and ln.strip().startswith("- ")):
                last = j
                j += 1
                continue
            break
        new = lines[:fc_i - 1] + _chain_lines(vi, provider, models, nl) + lines[last + 1:]
        return "".join(new), "обновил список запасных моделей для картинок"
    new = lines[:vis_end] + _chain_lines(vi, provider, models, nl) + lines[vis_end:]
    return "".join(new), "добавил запасные модели для картинок"


FREE_ONLY_NOTE = "# my-duet: запасные модели только бесплатные"


def ensure_free_only_text(text: str) -> str:
    """auxiliary.free_only: true — Hermes не уйдёт на платную модель OpenRouter для побочных задач.
    Ставим, только если ключа ещё нет; если ты сам вписал false, не трогаем."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    aux_i = _key_line(lines, 0, len(lines), "auxiliary", 0)
    if aux_i < 0:
        return text
    aux_end = _block_end(lines, aux_i, 0)
    ci = _child_indent(lines, aux_i + 1, aux_end, 2)
    if re.search(r"^ {%d}free_only\s*:" % ci, "".join(lines[aux_i + 1:aux_end]), re.M):
        return text
    add = [" " * ci + FREE_ONLY_NOTE + nl, " " * ci + "free_only: true" + nl]
    return "".join(lines[:aux_i + 1] + add + lines[aux_i + 1:])


def _strip_chain(cfg: dict) -> dict:
    import copy
    c = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    vis = ((c.get("auxiliary") or {}).get("vision")) if isinstance(c.get("auxiliary"), dict) else None
    if isinstance(vis, dict):
        vis.pop("fallback_chain", None)
        if not vis:
            c["auxiliary"].pop("vision", None)
    if isinstance(c.get("auxiliary"), dict) and c["auxiliary"].get("free_only") is True:
        c["auxiliary"].pop("free_only")
    if isinstance(c.get("auxiliary"), dict) and not c["auxiliary"]:
        c.pop("auxiliary", None)
    return c


def _write_with_backup(path: Path, text: str, bom: bool, backup_copy: bool = True) -> Path | None:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak-myduet-{stamp}") if backup_copy else None
    if backup is not None:
        shutil.copy2(path, backup)
    olds = sorted(path.parent.glob(f"{path.name}.bak-myduet-*"))
    for old in olds[:-KEEP_BACKUPS]:
        try:
            old.unlink()
        except OSError:
            pass
    tmp = path.with_name(path.name + ".myduet-tmp")
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return backup


def apply_chain(path: Path, provider: str, models: list[str]) -> dict:
    """Пишет fallback_chain в config.yaml, только если результат читается и всё остальное в нём не изменилось."""
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    old_cfg = yaml.safe_load(text) or {}
    cur = read_vision_config(path).get("fallback_chain")
    aux_old = old_cfg.get("auxiliary") if isinstance(old_cfg, dict) else None
    has_free_only = isinstance(aux_old, dict) and "free_only" in aux_old
    want = [{"provider": provider, "model": m} for m in models]
    if cur == want and has_free_only:
        return {"changed": False, "ok": True, "status": "запасные модели для картинок уже на месте"}
    if cur == want:
        new_text, what = text, "запасные модели уже были"
    else:
        new_text, what = edit_config_text(text, provider, models)
        if not new_text:
            return {"changed": False, "ok": False, "status": what}
    if not has_free_only:
        new_text = ensure_free_only_text(new_text)
        what += "; включил «только бесплатные» (auxiliary.free_only)"
    if new_text == text:
        return {"changed": False, "ok": True, "status": "запасные модели для картинок уже на месте"}
    try:
        new_cfg = yaml.safe_load(new_text) or {}
    except yaml.YAMLError as exc:
        return {"changed": False, "ok": False, "status": f"правка не прошла проверку YAML ({exc.__class__.__name__}), файл не трогал"}
    got = (((new_cfg.get("auxiliary") or {}).get("vision")) or {}).get("fallback_chain")
    if got != want or _strip_chain(new_cfg) != _strip_chain(old_cfg):
        return {"changed": False, "ok": False, "status": "правка изменила бы что-то лишнее в config.yaml, файл не трогал"}
    backup = _write_with_backup(path, new_text, bom)
    return {"changed": True, "ok": True, "status": what, "backup": str(backup)}


async def ensure_fallback(force: bool = False) -> dict:
    """Проверяет и при необходимости дописывает запасные модели для картинок в config.yaml Hermes."""
    res: dict = {"at": time.time(), "file": "", "primary": "", "fallbacks": [], "checked_online": False}
    try:
        if not force and not auto_enabled():
            res.update(ok=None, status="выключено в .env (VISION_FALLBACK_AUTO=false)")
            return _remember(res)
        path = hermes_config_path()
        if not path:
            res.update(ok=False, status="не нашёл config.yaml Hermes (%LOCALAPPDATA%\\hermes или HERMES_CONFIG_DIR в .env)")
            return _remember(res)
        res["file"] = str(path)
        vis = read_vision_config(path)
        primary = primary_model(vis)
        res["primary"] = primary
        src = original_vision() if is_proxy_config(vis) else vis
        prov = str(src.get("provider") or "auto").strip().lower()
        if prov not in ("openrouter", "auto", "") and not _openrouter_key_present():
            res.update(ok=False, status=f"модель для картинок идёт через «{prov}», а ключа OpenRouter для запасных нет")
            return _remember(res)
        avail = await free_vision_models()
        res["checked_online"] = avail is not None
        models = pick_fallbacks(primary, avail)
        if not models:
            res.update(ok=False, status="не нашёл ни одной бесплатной модели с картинками на OpenRouter")
            return _remember(res)
        res["fallbacks"] = models
        out = await asyncio.to_thread(apply_chain, path, "openrouter", models)
        res.update(out)
        # картинки, которые агент смотрит сам (vision_analyze), — тоже через приложение
        from .usage import openrouter_key
        px = await asyncio.to_thread(ensure_proxy, path, bool(openrouter_key()[0]), not out.get("changed"))
        res["proxy"] = px.get("proxy")
        res["proxy_status"] = px.get("proxy_status")
        if px.get("backup") and not res.get("backup"):
            res["backup"] = px["backup"]
        if px.get("proxy_error"):
            res["ok"] = False
        if px.get("changed"):
            res["changed"] = True
            res["status"] = f"{res.get('status')}; {px.get('proxy_status')}"
    except Exception as exc:  # запуск приложения не должен падать из-за этого
        res.update(ok=False, status=f"не получилось: {type(exc).__name__}: {exc}")
    return _remember(res)


def _remember(res: dict) -> dict:
    LAST.clear()
    LAST.update(res)
    lvl = 30 if res.get("ok") is False else 20
    extra = f" (копия старого файла: {res['backup']})" if res.get("backup") else ""
    if res.get("proxy_status"):
        runlog.log.log(lvl, f"Картинки агента (vision_analyze): {res['proxy_status']}")
    runlog.log.log(lvl, f"Картинки: {res.get('status')}; основная модель «{res.get('primary') or 'не задана'}», "
                        f"запасные: {', '.join(res.get('fallbacks') or []) or 'нет'}"
                        + ("" if res.get("checked_online") else " (список OpenRouter не получил, взял свой)") + extra)
    return res


def status() -> dict:
    out = dict(LAST)
    path = hermes_config_path()
    out["file"] = out.get("file") or (str(path) if path else "")
    if path:
        try:
            vis = read_vision_config(path)
            out["primary"] = primary_model(vis)
            out["provider"] = str(vis.get("provider") or "auto")
            chain = vis.get("fallback_chain") or []
            out["chain"] = [str(e.get("model") or e.get("provider")) for e in chain if isinstance(e, dict)]
        except Exception as exc:
            out["read_error"] = f"{type(exc).__name__}: {exc}"
    out["auto"] = auto_enabled()
    out["proxy"] = proxy_status()
    return out


# ------------------------------------------------------------------ журнал Hermes: что было с картинкой

_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_VISION_LINE = re.compile(r"(auxiliary vision|vision_analyze|vision\b.*(fallback|failed|error|exhausted|503|429))", re.I)


def hermes_log_path() -> Path | None:
    for d in hermes_dirs():
        p = d / "logs" / "agent.log"
        if p.is_file():
            return p
    return None


def vision_log_lines(since: float, path: Path | None = None, max_bytes: int = 600_000, limit: int = 20) -> list[str]:
    """Строки журнала Hermes про картинки, начиная с момента since (time.time()). Время в журнале — местное."""
    path = path or hermes_log_path()
    if not path:
        return []
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - max_bytes))
            chunk = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    start = dt.datetime.fromtimestamp(since - 2).replace(microsecond=0)
    out = []
    for ln in chunk.splitlines():
        m = _TS.match(ln)
        if not m:
            continue
        try:
            t = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if t < start or not _VISION_LINE.search(ln):
            continue
        out.append(ln[:400])
    return out[-limit:]


def has_images(messages: list[dict]) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            n += sum(1 for p in c if isinstance(p, dict) and p.get("type") in ("image_url", "input_image"))
    return n


# ================================================================== чтение фото в самом приложении
# Почему: Hermes после 429 у первой запасной модели ставит паузу на весь OpenRouter и до остальных
# бесплатных моделей не доходит. Поэтому приложение само спрашивает бесплатные модели по очереди
# (у каждой своя ошибка, общий провайдер не «выключается»), а модели отдаёт текст: описание фото.

ROUTER_FREE = "openrouter/free"  # бесплатный маршрутизатор OpenRouter: сам выбирает бесплатную модель с картинками
DESC_MAX = 6000
_MODELS_CACHE: dict = {"at": 0.0, "data": None}


def in_app_mode() -> str:
    """auto — читать фото в приложении, если основная модель сама картинки не видит; always; off."""
    v = os.environ.get("VISION_IN_APP", "auto").strip().lower()
    return v if v in ("auto", "always", "off") else "auto"


async def openrouter_models(timeout: float = 10) -> dict | None:
    """id -> входы модели (text, image...). Кэш на 6 часов. None — список не получил."""
    if _MODELS_CACHE["data"] is not None and time.time() - _MODELS_CACHE["at"] < 6 * 3600:
        return _MODELS_CACHE["data"]
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{config.OPENROUTER_API_BASE}/models")
            if r.status_code != 200:
                return _MODELS_CACHE["data"]
            data = r.json().get("data") or []
    except Exception:
        return _MODELS_CACHE["data"]
    out = {}
    for m in data:
        if isinstance(m, dict) and m.get("id"):
            arch = m.get("architecture") or {}
            out[str(m["id"])] = {"in": list(arch.get("input_modalities") or []),
                                 "out": list(arch.get("output_modalities") or ["text"])}
    _MODELS_CACHE.update(at=time.time(), data=out)
    return out


def _is_free(model: str) -> bool:
    return model.endswith(":free") or model == ROUTER_FREE


async def model_sees_images(model: str) -> bool | None:
    """True/False по списку OpenRouter; None — модель не нашлась или список не получен."""
    if not model:
        return None
    models = await openrouter_models()
    if not models or model not in models:
        return None
    return "image" in models[model]["in"]


async def reader_models() -> list[str]:
    """Порядок бесплатных моделей для чтения фото: модель Hermes для картинок, любимые, остальные, маршрутизатор."""
    primary = ""
    path = hermes_config_path()
    if path:
        try:
            primary = primary_model(read_vision_config(path))
        except Exception:
            primary = ""
    models = await openrouter_models()
    avail = None if models is None else [m for m, v in models.items()
                                         if m.endswith(":free") and "image" in v["in"] and "text" in v["out"]]
    order: list[str] = []
    if primary.endswith(":free") and (avail is None or primary in avail):
        order.append(primary)
    pref = [m for m in preferred_models() if m not in order]
    order += [m for m in pref if avail is None or m in avail]
    for m in (avail or []):
        if m not in order and len(order) < 6:
            order.append(m)
    order = order[:6]
    order.append(ROUTER_FREE)
    return [m for m in order if _is_free(m)]


def _desc_cache(path: Path) -> Path:
    return path.with_name(path.name + ".myduet-vision.json")


def cached_description(path: Path) -> dict | None:
    p = _desc_cache(path)
    if not p.is_file():
        return None
    try:
        import json
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and d.get("text") else None
    except Exception:
        return None


def _save_description(path: Path, model: str, text: str) -> None:
    import json
    try:
        _desc_cache(path).write_text(json.dumps({"model": model, "text": text, "at": time.time()}, ensure_ascii=False),
                                     encoding="utf-8")
    except OSError:
        pass


def _prompt(question: str, name: str) -> str:
    q = (question or "").strip()[:1500] or "(вопроса нет, просто опиши)"
    return ("Ты помогаешь ассистенту, который сам картинку не видит. Опиши картинку так, чтобы он мог ответить "
            "пользователю, не глядя на неё.\n"
            "1. Перепиши дословно весь текст на картинке: надписи, интерфейс, кнопки, цифры, код, ошибки, таблицы.\n"
            "2. Опиши, что изображено: предметы, люди (без догадок о личности), расположение, цвета, важные детали.\n"
            "3. Если это скриншот программы или сайта — какая программа, что открыто, что выделено.\n"
            f"Файл: {name}. Вопрос пользователя к картинке: «{q}»\n"
            "Пиши по-русски, без вступлений, только факты, которые видно.")


def _err_kind(status: int, text: str) -> str:
    low = text.lower()
    if status == 429 and ("free-models-per-day" in low or "per-day" in low or "daily" in low):
        return "day_limit"
    if status in (401, 403):
        return "key"
    if status == 402:
        return "balance"
    if status == 429 or status >= 500 or status == 408:
        return "busy"
    return "skip"  # 400/404: модель картинку не приняла или её больше нет — просто следующая


async def describe_image(path: Path, name: str, question: str, *, key: str, models: list[str], trace=None,
                         on_try=None, deadline_sec: float = 150, pause_sec: float = 12, timeout: float = 70) -> dict:
    """Пробует модели по очереди, два круга с паузой. -> {ok, text, model, tries:[...], reason}"""
    from . import files
    body_img = {"type": "image_url", "image_url": {"url": _small_data_url(path, name) or files.image_data_url(path, name)}}
    messages = [{"role": "user", "content": [{"type": "text", "text": _prompt(question, name)}, body_img]}]
    return await call_free_models(messages, key=key, models=models, trace=trace, on_try=on_try,
                                  deadline_sec=deadline_sec, pause_sec=pause_sec, timeout=timeout,
                                  extra={"max_tokens": 1500, "temperature": 0.2})


async def call_free_models(messages: list, *, key: str, models: list[str], trace=None, on_try=None,
                           deadline_sec: float = 150, pause_sec: float = 12, timeout: float = 70,
                           extra: dict | None = None, label: str = "картинка") -> dict:
    """Один и тот же запрос к бесплатным моделям OpenRouter по очереди, два круга с паузой.
    У каждой модели своя ошибка: 429/503 у одной не «выключает» остальные.
    -> {ok, text, model, response, tries:[...], reason, status}"""
    tries: list[dict] = []
    models = [m for m in models if _is_free(m)]  # платные сюда не попадают никогда
    if not key:
        return {"ok": False, "tries": tries, "status": 401,
                "reason": "нет ключа OpenRouter (OPENROUTER_API_KEY ни в .env приложения, ни в .env Hermes)"}
    if not models:
        return {"ok": False, "tries": tries, "status": 503, "reason": "нет ни одной бесплатной модели для картинок"}
    t_end = time.monotonic() + deadline_sec
    url = f"{config.OPENROUTER_API_BASE}/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
               "HTTP-Referer": "https://github.com/JavidOmarov/my-duet-app", "X-Title": "My Duet"}
    stop_reason = ""

    def note(msg, lvl=20):
        if trace is not None:
            trace.note(msg, lvl)

    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10)) as client:
        for rnd in (1, 2):
            busy_this_round = False
            if rnd == 2:
                left = t_end - time.monotonic()
                if left < pause_sec + 10:
                    break
                note(f"{label}: все модели заняты, жду {pause_sec:.0f}s и пробую второй круг", 30)
                await asyncio.sleep(pause_sec)
            for model in models:
                if time.monotonic() > t_end:
                    stop_reason = "кончилось время на чтение картинки"
                    break
                if any(t["model"] == model and t["kind"] == "skip" for t in tries):
                    continue
                if on_try:
                    await on_try(model, rnd)
                t0 = time.monotonic()
                payload = dict(extra or {})
                payload.update(model=model, messages=messages, stream=False)
                left = max(10.0, min(timeout, t_end - time.monotonic() + 5))  # не дольше общего срока
                try:
                    r = await client.post(url, json=payload, headers=headers, timeout=httpx.Timeout(left, connect=10))
                    status, txt = r.status_code, r.text
                except httpx.TimeoutException:
                    status, txt = 408, "таймаут"
                except httpx.HTTPError as exc:
                    status, txt = 599, f"{type(exc).__name__}"
                took = time.monotonic() - t0
                text, got_model, j = "", model, None
                if status == 200:
                    try:
                        j = r.json()
                        if isinstance(j.get("error"), dict):  # OpenRouter иногда кладёт ошибку в ответ 200
                            err = j["error"]
                            status = int(err.get("code") or 502) if str(err.get("code") or "").isdigit() else 502
                            txt = json_dumps(err)
                        else:
                            msg = ((j.get("choices") or [{}])[0].get("message") or {})
                            text = msg.get("content") or ""
                            got_model = j.get("model") or model
                    except Exception:
                        status, txt = 502, "ответ не JSON"
                if status == 200 and isinstance(text, str) and text.strip():
                    tries.append({"model": model, "status": 200, "kind": "ok", "sec": round(took, 1)})
                    note(f"{label}: прочитала модель {got_model} за {took:.1f}s ({len(text)} символов)")
                    return {"ok": True, "text": text.strip()[:DESC_MAX], "model": got_model, "tries": tries,
                            "response": j, "status": 200}
                if status == 200:
                    status, txt = 502, "пустой ответ"
                kind = _err_kind(status, txt)
                tries.append({"model": model, "status": status, "kind": kind, "sec": round(took, 1), "error": _short_err(txt)})
                note(f"{label}: {model} — ошибка {status} за {took:.1f}s: {_short_err(txt)}", 30)
                if kind == "day_limit":
                    return {"ok": False, "tries": tries, "status": 429,
                            "reason": "дневной лимит бесплатных запросов OpenRouter кончился "
                                      "(он общий для всех бесплатных моделей, сброс в 00:00 UTC)"}
                if kind == "key":
                    return {"ok": False, "tries": tries, "status": 401, "reason": "OpenRouter не принял ключ"}
                if kind == "balance":
                    return {"ok": False, "tries": tries, "status": 402, "reason": "OpenRouter отказал из-за баланса (402)"}
                if kind == "busy":
                    busy_this_round = True
            if stop_reason or not busy_this_round:
                break
    return {"ok": False, "tries": tries, "status": 503,
            "reason": stop_reason or "все бесплатные модели для картинок сейчас заняты или недоступны"}


def json_dumps(x) -> str:
    import json
    return json.dumps(x, ensure_ascii=False)


def _short_err(txt: str) -> str:
    """Самое полезное из ответа OpenRouter: metadata.raw или message, без лишнего."""
    import json
    try:
        j = json.loads(txt)
        err = j.get("error", j) if isinstance(j, dict) else {}
        raw = ((err.get("metadata") or {}).get("raw")) if isinstance(err, dict) else None
        msg = raw or (err.get("message") if isinstance(err, dict) else "") or txt
        return str(msg)[:220]
    except Exception:
        return (txt or "")[:220]


def _small_data_url(path: Path, name: str, max_bytes: int = 1_500_000, side: int = 1800) -> str:
    """Большое фото с телефона уменьшаем (если стоит Pillow), чтобы не гонять мегабайты на каждую попытку."""
    try:
        if path.stat().st_size <= max_bytes:
            return ""
        import base64
        import io
        from PIL import Image
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((side, side))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return ""


# ================================================================== приложение = «модель для картинок» Hermes
# Почему: картинки, которые агент смотрит сам (инструмент vision_analyze, скриншоты браузера, видео),
# Hermes отправляет в auxiliary.vision напрямую, мимо приложения. Там NVIDIA отвечает 503, а после 429
# у первой запасной Hermes ставит паузу на весь OpenRouter и остальные бесплатные модели не пробует.
# Поэтому в config.yaml Hermes auxiliary.vision указывает на само приложение (http://127.0.0.1:<порт>/vision/v1),
# а приложение перебирает бесплатные модели по очереди (call_free_models) и отдаёт Hermes обычный ответ.
# Если приложение закрыто, Hermes уйдёт на свой список fallback_chain (он остаётся в config.yaml).

PROXY_MODEL = "my-duet/free-vision"
PROXY_KEYS = ("provider", "model", "base_url", "api_key")
PROXY_NOTE = ("# my-duet: картинки для Hermes читает приложение My Duet (бесплатные модели по очереди). "
              "Вернуть как было: VISION_PROXY=false в .env приложения и перезапуск")
PROXY_LAST: list[dict] = []  # последние запросы Hermes к приложению за картинками (для «Состояния»)


def proxy_enabled() -> bool:
    return _bool_env("VISION_PROXY", True)


def proxy_base_url() -> str:
    host = config.APP_HOST if config.APP_HOST not in ("0.0.0.0", "::", "", "localhost") else "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{config.APP_PORT}/vision/v1"


def _state_path() -> Path:
    return config.DATA_DIR / "vision-proxy.json"


def load_state() -> dict:
    import json
    try:
        d = json.loads(_state_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(d: dict) -> None:
    import json
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def proxy_token() -> str:
    """Пароль, по которому приложение узнаёт Hermes. Хранится в data/vision-proxy.json и в config.yaml Hermes."""
    st = load_state()
    tok = str(st.get("token") or "")
    if len(tok) < 32:
        import secrets
        tok = "myduet-vision-" + secrets.token_urlsafe(32)
        st["token"] = tok
        _save_state(st)
    return tok


def check_token(header: str) -> bool:
    import hmac
    tok = str(load_state().get("token") or "")
    got = (header or "").strip()
    if got.lower().startswith("bearer "):
        got = got[7:].strip()
    return bool(tok) and len(tok) >= 32 and hmac.compare_digest(got.encode(), tok.encode())


def is_proxy_config(vis: dict) -> bool:
    return str(vis.get("base_url") or "").rstrip("/").endswith("/vision/v1") and str(vis.get("model") or "") == PROXY_MODEL


def original_vision() -> dict:
    """Как было в auxiliary.vision до приложения (provider/model/base_url/api_key; None — ключа не было)."""
    o = load_state().get("original")
    return o if isinstance(o, dict) else {}


def primary_model(vis: dict) -> str:
    """Основная модель для картинок: если config.yaml уже указывает на приложение — та, что была до него."""
    if is_proxy_config(vis):
        return str(original_vision().get("model") or "")
    return str(vis.get("model") or "")


def _yaml_str(v: str) -> str:
    import json
    return json.dumps(str(v), ensure_ascii=False)


_SCALAR = r"^( *){key}\s*:(.*)$"


def _trailing_comment(raw_val: str) -> str:
    """Комментарий в конце строки «ключ: значение  # ...» (значение может быть в кавычках)."""
    m = re.match(r"""^\s*("(?:[^"\\]|\\.)*"|'(?:[^']|'')*')(\s+#.*)?\s*$""", raw_val)
    if m:
        return m.group(2) or ""
    m = re.search(r"\s+#.*$", raw_val)
    return m.group(0) if m else ""


def set_vision_keys_text(text: str, values: dict) -> tuple[str, str]:
    """Ставит в auxiliary.vision ключи-строки (None — убрать ключ), не трогая комментарии и всё остальное.
    Возвращает (новый текст, что сделано); пустой текст — менять нельзя (причина во втором)."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += nl
    want_note = str(values.get("base_url") or "").rstrip("/").endswith("/vision/v1")

    def locate():
        aux_i = _key_line(lines, 0, len(lines), "auxiliary", 0)
        if aux_i < 0:
            return None
        aux_end = _block_end(lines, aux_i, 0)
        ci = _child_indent(lines, aux_i + 1, aux_end, 2)
        vis_i = _key_line(lines, aux_i + 1, aux_end, "vision", ci)
        return aux_i, aux_end, ci, vis_i

    loc = locate()
    if loc is None:
        if re.search(r"^auxiliary\s*:", text, re.M):
            return "", "в config.yaml блок auxiliary записан в одну строку, не трогаю его"
        lines += [nl, "auxiliary:" + nl]
        loc = locate()
    aux_i, aux_end, ci, vis_i = loc
    if vis_i < 0:
        if re.search(r"^ {%d}vision\s*:" % ci, "".join(lines[aux_i + 1:aux_end]), re.M):
            return "", "в config.yaml блок auxiliary.vision записан в одну строку, не трогаю его"
        lines[aux_end:aux_end] = [" " * ci + "vision:" + nl]
        aux_i, aux_end, ci, vis_i = locate()
    for key, val in values.items():
        vis_end = _block_end(lines, vis_i, ci)
        vi = _child_indent(lines, vis_i + 1, vis_end, ci * 2)
        if vi <= ci:
            vi = ci * 2
        rx = re.compile(_SCALAR.format(key=re.escape(key)))
        hit = -1
        for i in range(vis_i + 1, vis_end):
            m = rx.match(lines[i].rstrip("\r\n"))
            if m and len(m.group(1)) == vi:
                hit = i
                break
        if hit >= 0:
            rest = re.sub(r"\s+#.*$", "", rx.match(lines[hit].rstrip("\r\n")).group(2)).strip()
            nxt = next((j for j in range(hit + 1, vis_end) if not _is_blank_or_comment(lines[j])), -1)
            if not rest and nxt >= 0 and _indent(lines[nxt]) > vi:
                return "", f"в config.yaml у auxiliary.vision.{key} сложное значение, не трогаю"
            if val is None:
                del lines[hit]
            else:
                raw_val = rx.match(lines[hit].rstrip("\r\n")).group(2)
                lines[hit] = " " * vi + f"{key}: {_yaml_str(val)}" + _trailing_comment(raw_val) + nl
        elif val is not None:
            lines[vis_i + 1:vis_i + 1] = [" " * vi + f"{key}: {_yaml_str(val)}" + nl]
    # пометка, чтобы было видно, кто поменял и как вернуть
    note_idx = [i for i, ln in enumerate(lines) if ln.strip() == PROXY_NOTE]
    for i in reversed(note_idx):
        del lines[i]
    if want_note:
        aux_i, aux_end, ci, vis_i = locate()
        vis_end = _block_end(lines, vis_i, ci)
        vi = _child_indent(lines, vis_i + 1, vis_end, ci * 2)
        lines[vis_i + 1:vis_i + 1] = [" " * vi + PROXY_NOTE + nl]
    return "".join(lines), "ok"


def _without_keys(cfg: dict) -> dict:
    import copy
    c = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    aux = c.get("auxiliary")
    if isinstance(aux, dict) and isinstance(aux.get("vision"), dict):
        for k in PROXY_KEYS:
            aux["vision"].pop(k, None)
        if not aux["vision"]:
            aux.pop("vision")
        if not aux:
            c.pop("auxiliary")
    return c


def apply_vision_keys(path: Path, values: dict, what: str, backup_copy: bool = True) -> dict:
    """Пишет ключи auxiliary.vision, только если YAML читается и больше ничего в файле не изменилось."""
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    old_cfg = yaml.safe_load(text) or {}
    new_text, why = set_vision_keys_text(text, values)
    if not new_text:
        return {"changed": False, "ok": False, "status": why}
    if new_text == text:
        return {"changed": False, "ok": True, "status": "уже на месте"}
    try:
        new_cfg = yaml.safe_load(new_text) or {}
    except yaml.YAMLError as exc:
        return {"changed": False, "ok": False, "status": f"правка не прошла проверку YAML ({exc.__class__.__name__}), файл не трогал"}
    vis = ((new_cfg.get("auxiliary") or {}).get("vision")) or {}
    got_ok = all((vis.get(k) == v) if v is not None else (k not in vis) for k, v in values.items())
    if not got_ok or _without_keys(new_cfg) != _without_keys(old_cfg):
        return {"changed": False, "ok": False, "status": "правка изменила бы что-то лишнее в config.yaml, файл не трогал"}
    backup = _write_with_backup(path, new_text, bom, backup_copy)
    return {"changed": True, "ok": True, "status": what, **({"backup": str(backup)} if backup else {})}


def ensure_proxy(path: Path, has_key: bool, backup_copy: bool = True) -> dict:
    """Включает (или по VISION_PROXY=false выключает) чтение картинок Hermes через приложение."""
    vis = read_vision_config(path)
    ours = is_proxy_config(vis)
    if not proxy_enabled():
        if not ours:
            return {"proxy": False, "proxy_status": "выключено (VISION_PROXY=false)"}
        orig = original_vision()
        back = {k: orig.get(k) for k in PROXY_KEYS} if orig else {"provider": "auto", "model": None, "base_url": None, "api_key": None}
        res = apply_vision_keys(path, back, "вернул в config.yaml Hermes прежнюю модель для картинок", backup_copy)
        return {"proxy": False, "proxy_status": res["status"], "changed": res.get("changed"),
                **({"backup": res["backup"]} if res.get("backup") else {})}
    if not has_key:
        return {"proxy": ours, "proxy_status": "нет ключа OpenRouter, картинки через приложение не включаю"}
    if not ours:
        st = load_state()
        st["original"] = {k: (vis.get(k) if k in vis else None) for k in PROXY_KEYS}
        st["original_at"] = time.time()
        _save_state(st)
    want = {"provider": "custom", "model": PROXY_MODEL, "base_url": proxy_base_url(), "api_key": proxy_token()}
    res = apply_vision_keys(path, want, "картинки для Hermes теперь читает приложение (бесплатные модели по очереди)",
                            backup_copy)
    ok = res["ok"]
    return {"proxy": ok, "changed": res.get("changed"), "proxy_status": res["status"] if res["status"] != "уже на месте"
            else "картинки для Hermes читает приложение (бесплатные модели по очереди)",
            **({"backup": res["backup"]} if res.get("backup") else {}), **({} if ok else {"proxy_error": True})}


# ------------------------------------------------------------------ сам ответ Hermes

def _parts(messages: list) -> tuple[int, int]:
    img = vid = 0
    for m in messages or []:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, list):
            for p in c:
                t = p.get("type") if isinstance(p, dict) else ""
                img += t in ("image_url", "input_image")
                vid += t in ("video_url", "input_video")
    return img, vid


async def proxy_models(video: bool) -> list[str]:
    models = await reader_models()
    if not video:
        return models
    info = await openrouter_models() or {}
    vids = [m for m in models if "video" in (info.get(m, {}).get("in") or [])]
    for m, v in info.items():
        if m.endswith(":free") and "video" in v["in"] and "text" in v["out"] and m not in vids:
            vids.append(m)
    return vids[:6] or models


async def proxy_chat(body: dict, trace=None) -> tuple[int, dict]:
    """Запрос Hermes (формат OpenAI chat/completions) -> бесплатные модели OpenRouter по очереди.
    Возвращает (HTTP-статус, JSON для Hermes)."""
    from . import usage
    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list) or not messages:
        return 400, {"error": {"message": "messages is required", "type": "invalid_request_error", "code": 400}}
    n_img, n_vid = _parts(messages)
    extra = {}
    for k in ("temperature", "max_tokens", "max_completion_tokens", "top_p"):
        if isinstance(body.get(k), (int, float)) and not isinstance(body.get(k), bool):
            extra[k] = body[k]
    if "max_completion_tokens" in extra and "max_tokens" not in extra:
        extra["max_tokens"] = extra.pop("max_completion_tokens")
    extra.pop("max_completion_tokens", None)
    key = usage.openrouter_key()[0]
    models = await proxy_models(bool(n_vid))
    what = f"{n_img} картинок" if not n_vid else f"видео ({n_vid})"
    t0 = time.monotonic()
    runlog.log.info(f"Картинки для Hermes: запрос ({what}), модели по очереди: {', '.join(models)}")
    if trace is not None:
        trace.note(f"Hermes попросил прочитать {what} (инструмент агента), пробую бесплатные модели по очереди")
    res = await call_free_models(messages, key=key, models=models, trace=trace, extra=extra,
                                 deadline_sec=100, pause_sec=8, timeout=60, label="картинка для Hermes")
    took = round(time.monotonic() - t0, 1)
    rec = {"at": time.time(), "ok": res["ok"], "model": res.get("model", ""), "sec": took, "what": what,
           "tries": [f"{t['model']}: {t['status']}" for t in res.get("tries", [])], "reason": res.get("reason", "")}
    PROXY_LAST.insert(0, rec)
    del PROXY_LAST[10:]
    for t in res.get("tries", []):
        if t["kind"] != "ok":
            runlog.log.warning(f"Картинки для Hermes: {t['model']} — ошибка {t['status']}: {t.get('error', '')}")
    if res["ok"]:
        runlog.log.info(f"Картинки для Hermes: прочитала {res['model']} за {took}s")
        resp = res.get("response") or {}
        out = {"id": resp.get("id") or f"myduet-vision-{int(time.time() * 1000)}", "object": "chat.completion",
               "created": int(time.time()), "model": res["model"],
               "choices": [{"index": 0, "finish_reason": "stop",
                            "message": {"role": "assistant", "content": res["text"]}}]}
        if isinstance(resp.get("usage"), dict):
            out["usage"] = resp["usage"]
        return 200, out
    reason = res.get("reason") or "не получилось"
    runlog.log.warning(f"Картинки для Hermes: не прочитано за {took}s — {reason}")
    tried = ", ".join(rec["tries"]) or "ни одной"
    status = res.get("status") or 503
    if status in (401, 402):
        status = 503  # не «ключ/оплата Hermes»: это ключ OpenRouter приложения
    msg = f"My Duet: картинку прочитать не получилось — {reason}. Пробовал бесплатные модели: {tried}."
    return status, {"error": {"message": msg, "type": "rate_limit_error" if status == 429 else "server_error", "code": status}}


def proxy_status() -> dict:
    path = hermes_config_path()
    vis = {}
    if path:
        try:
            vis = read_vision_config(path)
        except Exception:
            vis = {}
    on = is_proxy_config(vis)
    return {"enabled": proxy_enabled(), "active": on, "url": proxy_base_url(),
            "original_model": str(original_vision().get("model") or "") if on else "",
            "last": [{k: v for k, v in r.items()} for r in PROXY_LAST[:5]]}
