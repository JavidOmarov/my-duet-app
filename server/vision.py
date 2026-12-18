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
