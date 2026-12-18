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


def _write_with_backup(path: Path, text: str, bom: bool) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak-myduet-{stamp}")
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
        primary = str(vis.get("model") or "")
        res["primary"] = primary
        prov = str(vis.get("provider") or "auto").strip().lower()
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
    except Exception as exc:  # запуск приложения не должен падать из-за этого
        res.update(ok=False, status=f"не получилось: {type(exc).__name__}: {exc}")
    return _remember(res)


def _remember(res: dict) -> dict:
    LAST.clear()
    LAST.update(res)
    lvl = 30 if res.get("ok") is False else 20
    extra = f" (копия старого файла: {res['backup']})" if res.get("backup") else ""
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
            out["primary"] = str(vis.get("model") or "")
            out["provider"] = str(vis.get("provider") or "auto")
            chain = vis.get("fallback_chain") or []
            out["chain"] = [str(e.get("model") or e.get("provider")) for e in chain if isinstance(e, dict)]
        except Exception as exc:
            out["read_error"] = f"{type(exc).__name__}: {exc}"
    out["auto"] = auto_enabled()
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
            primary = str(read_vision_config(path).get("model") or "")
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
    tries: list[dict] = []
    if not key:
        return {"ok": False, "tries": tries, "reason": "нет ключа OpenRouter (OPENROUTER_API_KEY ни в .env приложения, ни в .env Hermes)"}
    t_end = time.monotonic() + deadline_sec
    url = f"{config.OPENROUTER_API_BASE}/chat/completions"
    body_img = {"type": "image_url", "image_url": {"url": _small_data_url(path, name) or files.image_data_url(path, name)}}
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
                note(f"картинка: все модели заняты, жду {pause_sec:.0f}s и пробую второй круг", 30)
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
                payload = {"model": model, "max_tokens": 1500, "temperature": 0.2,
                           "messages": [{"role": "user", "content": [{"type": "text", "text": _prompt(question, name)}, body_img]}]}
                try:
                    r = await client.post(url, json=payload, headers=headers)
                    status, txt = r.status_code, r.text
                except httpx.TimeoutException:
                    status, txt = 408, "таймаут"
                except httpx.HTTPError as exc:
                    status, txt = 599, f"{type(exc).__name__}"
                took = time.monotonic() - t0
                text, got_model = "", model
                if status == 200:
                    try:
                        j = r.json()
                        if isinstance(j.get("error"), dict):  # OpenRouter иногда кладёт ошибку в ответ 200
                            err = j["error"]
                            status = int(err.get("code") or 502) if str(err.get("code") or "").isdigit() else 502
                            txt = json_dumps(err)
                        else:
                            text = ((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                            got_model = j.get("model") or model
                    except Exception:
                        status, txt = 502, "ответ не JSON"
                if status == 200 and text.strip():
                    tries.append({"model": model, "status": 200, "kind": "ok", "sec": round(took, 1)})
                    note(f"картинка: прочитала модель {got_model} за {took:.1f}s ({len(text)} символов)")
                    return {"ok": True, "text": text.strip()[:DESC_MAX], "model": got_model, "tries": tries}
                if status == 200:
                    status, txt = 502, "пустой ответ"
                kind = _err_kind(status, txt)
                tries.append({"model": model, "status": status, "kind": kind, "sec": round(took, 1), "error": _short_err(txt)})
                note(f"картинка: {model} — ошибка {status} за {took:.1f}s: {_short_err(txt)}", 30)
                if kind == "day_limit":
                    return {"ok": False, "tries": tries, "reason": "дневной лимит бесплатных запросов OpenRouter кончился "
                                                                  "(он общий для всех бесплатных моделей, сброс в 00:00 UTC)"}
                if kind == "key":
                    return {"ok": False, "tries": tries, "reason": "OpenRouter не принял ключ"}
                if kind == "balance":
                    return {"ok": False, "tries": tries, "reason": "OpenRouter отказал из-за баланса (402)"}
                if kind == "busy":
                    busy_this_round = True
            if stop_reason or not busy_this_round:
                break
    return {"ok": False, "tries": tries,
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
