"""Агенты, навыки и модели из набора my-duet.

Источник правды — .md файлы с шапкой (--- ... ---) в my-duet/agents и my-duet/skills
и config/engine.yaml. Админка пишет файлы в том же формате, делает копию старой версии
в my-duet/.history/ и пересобирает registry.json скриптом extras/registry/build_registry.py.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

from . import config

ROOT = config.MYDUET_DIR
FM = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,60}$")
DEPARTMENTS_DEFAULT = {
    "core": "Главный",
    "service": "Служебные",
    "marketing": "Маркетинг",
    "content": "Контент",
    "sales": "Продажи",
    "development": "Разработка",
    "course": "Курс",
    "tasks": "Отдельные задачи",
}
HERMES_DEFAULT_ENGINE = {
    "id": "",
    "label": "Модель Hermes по умолчанию",
    "provider": "hermes",
    "model": "",
    "free": True,
    "price_in": 0,
    "price_out": 0,
    "context": "",
    "note": "Та модель, что выбрана в самом Hermes (hermes model).",
    "ready": True,
}

_cache: dict = {"mtime": None, "data": None}


class RegistryError(Exception):
    pass


def valid_id(value: str) -> bool:
    return bool(ID_RE.match(value or ""))


def split_md(text: str) -> tuple[dict, str]:
    text = text.replace("\r\n", "\n")
    m = FM.match(text)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, text[m.end():]


def join_md(header: dict, body: str) -> str:
    head = yaml.safe_dump(header, allow_unicode=True, sort_keys=False, width=1000).strip()
    return f"---\n{head}\n---\n\n{body.lstrip()}"


def registry_path() -> Path:
    return ROOT / "registry.json"


def load() -> dict:
    """registry.json + модели. Перечитывает файл, только если он изменился."""
    p = registry_path()
    if not p.exists():
        return {
            "departments": DEPARTMENTS_DEFAULT,
            "active_engine": "",
            "engines": [],
            "agents": [],
            "skills": [],
            "missing": True,
        }
    mtime = p.stat().st_mtime
    if _cache["mtime"] != mtime:
        data = json.loads(p.read_text(encoding="utf-8"))
        data.setdefault("departments", DEPARTMENTS_DEFAULT)
        _cache.update(mtime=mtime, data=data)
    return _cache["data"]


def agent(agent_id: str) -> dict | None:
    return next((a for a in load().get("agents", []) if a["id"] == agent_id), None)


def skill(skill_id: str) -> dict | None:
    return next((s for s in load().get("skills", []) if s["id"] == skill_id), None)


def engines() -> list[dict]:
    """Модели для выпадающего списка: сначала «как в Hermes», потом список из engine.yaml."""
    items = [dict(HERMES_DEFAULT_ENGINE)]
    for e in load().get("engines", []):
        e = dict(e)
        if e.get("provider") == "claude-code":
            e["available"] = config.CLAUDE_CODE_ENABLED
            e["only_admin"] = True
            if not config.CLAUDE_CODE_ENABLED:
                e["why_off"] = "Включи CLAUDE_CODE_ENABLED=true в .env и войди в Claude Code в терминале."
        elif e.get("restricted"):
            e["available"] = False
            e["why_off"] = "Закрытый доступ: только для организаций, которые проверила Anthropic."
        else:
            e["available"] = bool(e.get("ready", True))
            if not e["available"]:
                e["why_off"] = "В config/engine.yaml не вписан id модели."
        items.append(e)
    return items


def engine(engine_id: str) -> dict | None:
    return next((e for e in engines() if e["id"] == (engine_id or "")), None)


def default_engine_id() -> str:
    return load().get("active_engine", "") or ""


def agent_prompt(agent_id: str) -> str:
    a = agent(agent_id)
    if not a:
        return ""
    path = (ROOT / a["prompt_file"]).resolve()
    if ROOT.resolve() not in path.parents or not path.exists():
        return ""
    _, body = split_md(path.read_text(encoding="utf-8"))
    return body.strip()


# ---------------- админка: чтение и запись файлов ----------------

def _agent_file(agent_id: str) -> Path | None:
    a = agent(agent_id)
    if a:
        return ROOT / a["prompt_file"]
    for p in (ROOT / "agents").glob("[0-9][0-9]-*.md"):
        h, _ = split_md(p.read_text(encoding="utf-8"))
        if h.get("name") == agent_id:
            return p
    return None


def read_agent(agent_id: str) -> dict:
    p = _agent_file(agent_id)
    if not p or not p.exists():
        raise RegistryError("Агент не найден")
    header, body = split_md(p.read_text(encoding="utf-8"))
    return {"id": agent_id, "file": str(p.relative_to(ROOT)), "header": header, "body": body}


def read_skill(skill_id: str) -> dict:
    if not valid_id(skill_id):
        raise RegistryError("Неверное имя навыка")
    p = ROOT / "skills" / skill_id / "SKILL.md"
    if not p.exists():
        raise RegistryError("Навык не найден")
    header, body = split_md(p.read_text(encoding="utf-8"))
    return {"id": skill_id, "file": str(p.relative_to(ROOT)), "header": header, "body": body}


def _backup(p: Path) -> None:
    if not p.exists():
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = ROOT / ".history" / p.relative_to(ROOT).parent / f"{p.stem}.{stamp}{p.suffix}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, dest)


def history(rel_file: str) -> list[dict]:
    p = (ROOT / rel_file).resolve()
    if ROOT.resolve() not in p.parents:
        raise RegistryError("Неверный путь")
    folder = ROOT / ".history" / Path(rel_file).parent
    if not folder.exists():
        return []
    out = []
    for f in sorted(folder.glob(f"{p.stem}.*{p.suffix}"), reverse=True):
        out.append({"name": f.name, "rel": str(f.relative_to(ROOT)), "size": f.stat().st_size,
                    "saved_at": f.stat().st_mtime})
    return out


def restore(rel_file: str, backup_rel: str) -> None:
    target = (ROOT / rel_file).resolve()
    src = (ROOT / backup_rel).resolve()
    hist = (ROOT / ".history").resolve()
    if ROOT.resolve() not in target.parents or hist not in src.parents or not src.exists():
        raise RegistryError("Неверный путь")
    _write_checked(target, src.read_text(encoding="utf-8"))


def rebuild(check_only: bool = False) -> tuple[bool, str]:
    script = ROOT / "extras" / "registry" / "build_registry.py"
    if not script.exists():
        return False, "Нет extras/registry/build_registry.py в наборе my-duet"
    # -X utf8: на Windows дочерний Python иначе пишет русский текст в кодировке системы (cp1251 и т.п.),
    # а мы читаем как UTF-8 — это и роняло вкладку «Состояние» с ошибкой 500.
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        console = exe[:-len("pythonw.exe")] + "python.exe"
        exe = console if Path(console).exists() else exe
    args = [exe, "-I", "-X", "utf8", str(script)] + (["--check"] if check_only else [])
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run(args, capture_output=True, timeout=120, env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, "Проверка набора не уложилась в 2 минуты (extras/registry/build_registry.py)"
    except OSError as exc:
        return False, f"Не смог запустить проверку набора: {exc}"
    return r.returncode == 0, (_decode(r.stdout) + _decode(r.stderr)).strip()


def _decode(b: bytes) -> str:
    """UTF-8, а если нет — кодировка системы; ничего не роняет."""
    if not b:
        return ""
    import locale
    for enc in ("utf-8", locale.getpreferredencoding(False) or "utf-8"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            pass
    return b.decode("cp1251", "replace")


def _write_checked(path: Path, text: str) -> str:
    """Пишет файл, проверяет весь набор. При ошибке возвращает старую версию."""
    old = path.read_text(encoding="utf-8") if path.exists() else None
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    ok, out = rebuild(check_only=True)
    if not ok:
        if old is None:
            path.unlink(missing_ok=True)
            if path.name == "SKILL.md" and not any(path.parent.iterdir()):
                path.parent.rmdir()
        else:
            path.write_text(old, encoding="utf-8")
        raise RegistryError(out)
    ok, out = rebuild()
    if not ok:
        raise RegistryError(out)
    _cache["mtime"] = None
    return out


def _next_number() -> str:
    nums = []
    for p in (ROOT / "agents").glob("[0-9][0-9]-*.md"):
        try:
            nums.append(int(p.name[:2]))
        except ValueError:
            pass
    return f"{(max(nums) + 1) if nums else 1:02d}"


def save_agent(agent_id: str | None, data: dict) -> dict:
    """data: name, description, tools, title, department, lead, skills, engine, body."""
    name = (data.get("name") or "").strip()
    if not valid_id(name):
        raise RegistryError("Имя агента: латиница, цифры и дефис, от 2 символов, например sales-helper")
    meta_in = data
    if not [x for x in (data.get("skills") or []) if x]:
        raise RegistryError("Отметь хотя бы один навык: так требует проверка набора (у каждого агента есть навыки).")
    if agent_id:
        current = read_agent(agent_id)
        path = ROOT / current["file"]
        header = current["header"]
        meta = dict(header.get("metadata") or {})
        version = int(meta.get("version") or 1) + 1
        number = str(meta.get("number") or path.name[:2])
        if name != agent_id:
            raise RegistryError("Имя существующего агента не меняется: на него ссылаются другие агенты")
    else:
        if agent(name) or _agent_file(name):
            raise RegistryError(f"Агент «{name}» уже есть")
        number = _next_number()
        path = ROOT / "agents" / f"{number}-{name}.md"
        header, meta, version = {}, {}, 1
    meta.update({
        "kind": "agent",
        "title": (meta_in.get("title") or name).strip(),
        "number": number,
        "department": (meta_in.get("department") or "tasks").strip(),
        "lead": (meta_in.get("lead") or None) or None,
        "skills": [s for s in (meta_in.get("skills") or []) if s],
        "engine": (meta_in.get("engine") or "").strip(),
        "version": version,
    })
    new_header = {"name": name, "description": (meta_in.get("description") or "").strip()}
    tools = (meta_in.get("tools") if "tools" in meta_in else header.get("tools")) or ""
    if tools:
        new_header["tools"] = tools
    new_header["metadata"] = meta
    body = meta_in.get("body") or ""
    if "## Вход и выход" not in body and name != "main-assistant":
        body = body.rstrip() + "\n\n## Вход и выход\n\n- **Вход:** что главный передаёт в брифе.\n- **Выход:** что агент возвращает.\n"
    log = _write_checked(path, join_md(new_header, body))
    return {"id": name, "file": str(path.relative_to(ROOT)), "log": log}


def save_skill(skill_id: str | None, data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not valid_id(name):
        raise RegistryError("Имя навыка: латиница, цифры и дефис, например price-check")
    path = ROOT / "skills" / name / "SKILL.md"
    if skill_id:
        if name != skill_id:
            raise RegistryError("Имя существующего навыка не меняется: на него ссылаются агенты")
        header, _ = split_md(path.read_text(encoding="utf-8"))
        meta = dict(header.get("metadata") or {})
        meta["version"] = int(meta.get("version") or 1) + 1
    else:
        if path.exists():
            raise RegistryError(f"Навык «{name}» уже есть")
        meta = {"kind": "skill", "used_by": [], "engine": "", "version": 1}
    meta["kind"] = "skill"
    meta["engine"] = (data.get("engine") or meta.get("engine") or "").strip()
    header = {"name": name, "description": (data.get("description") or "").strip(), "metadata": meta}
    log = _write_checked(path, join_md(header, data.get("body") or ""))
    return {"id": name, "file": str(path.relative_to(ROOT)), "log": log}


def delete_item(kind: str, item_id: str) -> str:
    """Не удаляет насовсем: переносит в my-duet/.trash/."""
    if kind == "agent":
        if item_id == "main-assistant":
            raise RegistryError("Главного агента удалить нельзя")
        users = [a["id"] for a in load().get("agents", []) if a.get("lead") == item_id]
        if users:
            raise RegistryError("Он руководитель у: " + ", ".join(users) + ". Сначала поменяй им руководителя.")
        p = _agent_file(item_id)
        src = p
    else:
        s = skill(item_id)
        if s and s.get("used_by"):
            raise RegistryError("Навык закреплён за: " + ", ".join(s["used_by"]) + ". Сначала убери его у агентов.")
        src = ROOT / "skills" / item_id
        if not valid_id(item_id):
            raise RegistryError("Неверное имя")
    if not src or not src.exists():
        raise RegistryError("Не найдено")
    trash = ROOT / ".trash" / time.strftime("%Y%m%d-%H%M%S")
    trash.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(trash / src.name))
    ok, out = rebuild()
    _cache["mtime"] = None
    if not ok:
        shutil.move(str(trash / src.name), str(src))
        rebuild()
        raise RegistryError(out)
    return out


# ---------------- модели (config/engine.yaml) ----------------

def engine_yaml_path() -> Path:
    return ROOT / "config" / "engine.yaml"


def set_active_engine(engine_id: str) -> str:
    p = engine_yaml_path()
    text = p.read_text(encoding="utf-8")
    cfg = yaml.safe_load(text) or {}
    ids = [m.get("id") for m in cfg.get("models") or []]
    if engine_id not in ids:
        raise RegistryError("Такой модели нет в списке")
    new_text, n = re.subn(r"(?m)^active:\s*\S+", f"active: {engine_id}", text, count=1)
    if n != 1:
        raise RegistryError("В config/engine.yaml не нашёл строку active:")
    return _write_checked(p, new_text)


def add_engine(data: dict) -> str:
    """Добавляет модель в конец списка models (перед overrides:)."""
    eid = (data.get("id") or "").strip()
    if not valid_id(eid.replace(".", "-")):
        raise RegistryError("id модели: латиница, цифры, точки и дефис")
    p = engine_yaml_path()
    text = p.read_text(encoding="utf-8")
    cfg = yaml.safe_load(text) or {}
    if eid in [m.get("id") for m in cfg.get("models") or []]:
        raise RegistryError("Модель с таким id уже есть")
    provider = (data.get("provider") or "openrouter").strip()
    if provider not in (cfg.get("providers") or {}):
        raise RegistryError("Нет такого провайдера в config/engine.yaml")
    item = {
        "id": eid,
        "label": (data.get("label") or eid).strip(),
        "provider": provider,
        "model": (data.get("model") or "").strip(),
        "free": bool(data.get("free")),
        "price_in": float(data.get("price_in") or 0),
        "price_out": float(data.get("price_out") or 0),
        "context": str(data.get("context") or ""),
        "reasoning": bool(data.get("reasoning")),
        "note": (data.get("note") or "Добавлена в админке приложения.").strip(),
    }
    if not item["model"]:
        raise RegistryError("Впиши id модели у провайдера, например nvidia/nemotron-3-ultra-550b-a55b:free")
    block = yaml.safe_dump([item], allow_unicode=True, sort_keys=False, width=1000)
    block = "\n".join("  " + line for line in block.strip().splitlines()) + "\n\n"
    marker = re.search(r"(?m)^(# [^\n]*\n)*overrides:", text)
    new_text = text[: marker.start()] + block + text[marker.start():] if marker else text.rstrip() + "\n" + block
    if not isinstance((yaml.safe_load(new_text) or {}).get("models"), list):
        raise RegistryError("Не получилось вставить модель, файл не изменён")
    return _write_checked(p, new_text)
