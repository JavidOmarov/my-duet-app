"""My Duet — приложение-интерфейс для твоих агентов. Запуск: python -m server (см. README)."""
import asyncio
import json
import shutil
import time
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth, brief, config, db, engines, files, registry, runlog, usage, vision

runlog.setup()

app = FastAPI(title="My Duet", docs_url=None, redoc_url=None, openapi_url=None)
STATIC = config.APP_DIR / "static"
SETUP_WARNING = auth.ensure_admin()
RUNS: dict[str, dict] = {}  # chat_id -> {"task": Task, "queues": [Queue]}
BG: set = set()  # фоновые задачи (утренняя сводка), чтобы их не собрал сборщик мусора


@app.on_event("startup")
async def _start_brief():
    runlog.info(f"=== My Duet запущен: папка {config.APP_DIR}, набор агентов {config.MYDUET_DIR}, режим {config.ENGINE_MODE}, "
                f"Hermes {config.HERMES_URL}, Claude Code {'включён' if config.CLAUDE_CODE_ENABLED else 'выключен'}")
    t = asyncio.create_task(brief.scheduler())
    BG.add(t)
    # Запасные модели для картинок в config.yaml Hermes (если NVIDIA отвечает 503, Hermes перейдёт на следующую).
    t2 = asyncio.create_task(vision.ensure_fallback())
    BG.add(t2)
    t2.add_done_callback(BG.discard)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
    )
    return resp


@app.exception_handler(registry.RegistryError)
async def registry_error(_, exc: registry.RegistryError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    """Вместо голой «Ошибка 500» — короткая причина на экране и полный след в журнале (вкладка «Логи»)."""
    runlog.error(f"Ошибка 500 на {request.method} {request.url.path}: {type(exc).__name__}: {exc}", exc=True)
    return JSONResponse({"detail": f"Внутренняя ошибка: {type(exc).__name__}: {str(exc)[:300]}. Подробности во вкладке «Логи»."},
                        status_code=500)


# ------------------------------------------------------------------ вход

class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
async def login(body: LoginIn, request: Request):
    key = (request.client.host if request.client else "?") + ":" + body.username.lower()
    if auth.too_many_attempts(key):
        raise HTTPException(429, "Слишком много попыток. Подожди 10 минут.")
    user = db.q1("SELECT * FROM users WHERE username = ?", (body.username.strip().lower(),))
    if not user or not auth.check_password(body.password, user["pw_hash"]):
        auth.note_failure(key)
        raise HTTPException(401, "Неверный логин или пароль")
    token = auth.create_session(user["id"])
    resp = JSONResponse({"ok": True})
    resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="lax", secure=config.COOKIE_SECURE,
                    max_age=auth.SESSION_DAYS * 86400, path="/")
    return resp


@app.post("/api/logout")
async def logout(request: Request):
    token = request.cookies.get(auth.COOKIE)
    if token:
        auth.drop_session(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.get("/api/setup")
async def setup_state():
    return {"warning": SETUP_WARNING or auth.ensure_admin()}


class PasswordIn(BaseModel):
    old: str
    new: str


@app.post("/api/me/password")
async def change_password(body: PasswordIn, user=Depends(auth.current_user)):
    row = db.q1("SELECT pw_hash FROM users WHERE id = ?", (user["id"],))
    if not auth.check_password(body.old, row["pw_hash"]):
        raise HTTPException(400, "Старый пароль не подходит")
    if len(body.new) < 8:
        raise HTTPException(400, "Новый пароль: не короче 8 символов")
    db.ex("UPDATE users SET pw_hash = ? WHERE id = ?", (auth.hash_password(body.new), user["id"]))
    return {"ok": True}


# ------------------------------------------------------------------ общие данные

def _engines_for(user: dict) -> list[dict]:
    out = []
    for e in registry.engines():
        e = dict(e)
        if e.get("only_admin") and user["role"] != "admin":
            e["available"] = False
            e["why_off"] = "Claude Code по подписке доступен только владельцу подписки."
        out.append(e)
    return out


@app.get("/api/bootstrap")
async def bootstrap(user=Depends(auth.current_user)):
    reg = registry.load()
    return {
        "me": user,
        "departments": reg.get("departments", {}),
        "agents": [
            {k: a.get(k) for k in ("id", "number", "title", "department", "department_title", "lead", "description", "engine", "skills")}
            for a in reg.get("agents", [])
        ],
        "engines": _engines_for(user),
        "default_engine": registry.default_engine_id(),
        "registry_missing": bool(reg.get("missing")),
        "myduet_dir": str(config.MYDUET_DIR),
        "projects": _projects(user),
    }


# ------------------------------------------------------------------ проекты

def _projects(user):
    return db.q(
        "SELECT p.*, (SELECT COUNT(*) FROM chats c WHERE c.project_id = p.id) AS chats, "
        "(SELECT COUNT(*) FROM project_files f WHERE f.project_id = p.id) AS files "
        "FROM projects p WHERE p.user_id = ? ORDER BY p.updated_at DESC",
        (user["id"],),
    )


def _project(pid: str, user: dict) -> dict:
    p = db.q1("SELECT * FROM projects WHERE id = ? AND user_id = ?", (pid, user["id"]))
    if not p:
        raise HTTPException(404, "Проект не найден")
    return p


def project_dir(pid: str) -> Path:
    return config.DATA_DIR / "projects" / pid / "files"


class ProjectIn(BaseModel):
    name: str | None = None
    description: str | None = None
    instructions: str | None = None


@app.get("/api/projects")
async def list_projects(user=Depends(auth.current_user)):
    return _projects(user)


@app.post("/api/projects")
async def create_project(body: ProjectIn, user=Depends(auth.current_user)):
    pid = db.new_id()
    db.ex(
        "INSERT INTO projects(id, user_id, name, description, instructions, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (pid, user["id"], (body.name or "Новый проект").strip()[:120], body.description or "", body.instructions or "", db.now(), db.now()),
    )
    project_dir(pid).mkdir(parents=True, exist_ok=True)
    return _project(pid, user)


@app.get("/api/projects/{pid}")
async def get_project(pid: str, user=Depends(auth.current_user)):
    p = _project(pid, user)
    p["files"] = db.q("SELECT id, name, size, mime, text_chars, created_at FROM project_files WHERE project_id = ? ORDER BY name", (pid,))
    p["chats"] = db.q("SELECT id, title, agent_id, engine_id, updated_at FROM chats WHERE project_id = ? ORDER BY updated_at DESC", (pid,))
    p["folder"] = str(project_dir(pid))
    return p


@app.patch("/api/projects/{pid}")
async def update_project(pid: str, body: ProjectIn, user=Depends(auth.current_user)):
    p = _project(pid, user)
    db.ex(
        "UPDATE projects SET name = ?, description = ?, instructions = ?, updated_at = ? WHERE id = ?",
        ((body.name if body.name is not None else p["name"]).strip()[:120] or p["name"],
         body.description if body.description is not None else p["description"],
         body.instructions if body.instructions is not None else p["instructions"], db.now(), pid),
    )
    return _project(pid, user)


@app.delete("/api/projects/{pid}")
async def delete_project(pid: str, user=Depends(auth.current_user)):
    _project(pid, user)
    db.ex("DELETE FROM chats WHERE project_id = ?", (pid,))
    db.ex("DELETE FROM projects WHERE id = ?", (pid,))
    shutil.rmtree(config.DATA_DIR / "projects" / pid, ignore_errors=True)
    return {"ok": True}


async def _save_upload(up: UploadFile, folder: Path) -> tuple[str, Path, int]:
    name = files.safe_name(up.filename or "file")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / name
    stem, suffix, n = dest.stem, dest.suffix, 1
    while dest.exists():
        dest = folder / f"{stem} ({n}){suffix}"
        n += 1
    size = 0
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    with dest.open("wb") as fh:
        while chunk := await up.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                fh.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, f"Файл больше {config.MAX_UPLOAD_MB} МБ")
            fh.write(chunk)
    return dest.name, dest, size


@app.post("/api/projects/{pid}/files")
async def upload_project_files(pid: str, request: Request, upload: list[UploadFile] = File(...), user=Depends(auth.current_user)):
    _project(pid, user)
    out = []
    for up in upload:
        name, dest, size = await _save_upload(up, project_dir(pid))
        text = await asyncio.to_thread(files.extract_text, dest, name)
        fid = db.new_id()
        db.ex(
            "INSERT INTO project_files(id, project_id, name, stored_path, size, mime, text_chars, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (fid, pid, name, str(dest), size, files.guess_mime(name), len(text), db.now()),
        )
        out.append({"id": fid, "name": name, "size": size, "text_chars": len(text)})
    db.ex("UPDATE projects SET updated_at = ? WHERE id = ?", (db.now(), pid))
    return out


@app.delete("/api/projects/{pid}/files/{fid}")
async def delete_project_file(pid: str, fid: str, user=Depends(auth.current_user)):
    _project(pid, user)
    f = db.q1("SELECT * FROM project_files WHERE id = ? AND project_id = ?", (fid, pid))
    if not f:
        raise HTTPException(404, "Файл не найден")
    Path(f["stored_path"]).unlink(missing_ok=True)
    db.ex("DELETE FROM project_files WHERE id = ?", (fid,))
    return {"ok": True}


@app.get("/api/projects/{pid}/files/{fid}")
async def download_project_file(pid: str, fid: str, user=Depends(auth.current_user)):
    _project(pid, user)
    f = db.q1("SELECT * FROM project_files WHERE id = ? AND project_id = ?", (fid, pid))
    if not f or not Path(f["stored_path"]).exists():
        raise HTTPException(404, "Файл не найден")
    return FileResponse(f["stored_path"], filename=f["name"])


# ------------------------------------------------------------------ вложения в сообщениях

@app.post("/api/uploads")
async def upload(upload: UploadFile = File(...), user=Depends(auth.current_user)):
    folder = config.DATA_DIR / "uploads" / user["id"] / db.new_id()
    name, dest, size = await _save_upload(upload, folder)
    uid = db.new_id()
    db.ex(
        "INSERT INTO uploads(id, user_id, name, stored_path, size, mime, created_at) VALUES (?,?,?,?,?,?,?)",
        (uid, user["id"], name, str(dest), size, files.guess_mime(name), db.now()),
    )
    return {"id": uid, "name": name, "size": size, "is_image": files.is_image(name)}


@app.get("/api/uploads/{uid}")
async def get_upload(uid: str, user=Depends(auth.current_user)):
    u = db.q1("SELECT * FROM uploads WHERE id = ? AND user_id = ?", (uid, user["id"]))
    if not u or not Path(u["stored_path"]).exists():
        raise HTTPException(404, "Файл не найден")
    return FileResponse(u["stored_path"], filename=u["name"])


# ------------------------------------------------------------------ чаты

class ChatIn(BaseModel):
    project_id: str | None = None
    agent_id: str | None = None
    engine_id: str | None = None
    title: str | None = None
    pinned: bool | None = None


def _chat(cid: str, user: dict) -> dict:
    c = db.q1("SELECT * FROM chats WHERE id = ? AND user_id = ?", (cid, user["id"]))
    if not c:
        raise HTTPException(404, "Чат не найден")
    return c


def _check_engine(engine_id: str, user: dict) -> str:
    e = next((x for x in _engines_for(user) if x["id"] == (engine_id or "")), None)
    if not e:
        raise HTTPException(400, "Такой модели нет в списке")
    if not e.get("available", True):
        raise HTTPException(400, e.get("why_off") or "Эта модель сейчас недоступна")
    return e["id"]


@app.get("/api/chats")
async def list_chats(project_id: str | None = None, q: str | None = None, user=Depends(auth.current_user)):
    sql = ("SELECT c.id, c.title, c.project_id, c.agent_id, c.engine_id, c.pinned, c.updated_at, p.name AS project_name "
           "FROM chats c LEFT JOIN projects p ON p.id = c.project_id WHERE c.user_id = ?")
    args: list = [user["id"]]
    if project_id:
        sql += " AND c.project_id = ?"
        args.append(project_id)
    if q:
        sql += " AND (c.title LIKE ? OR c.id IN (SELECT chat_id FROM messages WHERE content LIKE ?))"
        args += [f"%{q}%", f"%{q}%"]
    else:
        sql += " AND c.kind != 'brief'"  # сводки живут в разделе «Сводка», а не в списке чатов
    sql += " ORDER BY c.pinned DESC, c.updated_at DESC LIMIT 300"
    return db.q(sql, args)


@app.post("/api/chats")
async def create_chat(body: ChatIn, user=Depends(auth.current_user)):
    if body.project_id:
        _project(body.project_id, user)
    agent_id = body.agent_id or "main-assistant"
    if not registry.agent(agent_id) and registry.load().get("agents"):
        raise HTTPException(400, "Такого агента нет")
    engine_id = _check_engine(body.engine_id if body.engine_id is not None else registry.default_engine_id(), user)
    cid = db.new_id()
    db.ex(
        "INSERT INTO chats(id, user_id, project_id, title, agent_id, engine_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (cid, user["id"], body.project_id, "Новый чат", agent_id, engine_id, db.now(), db.now()),
    )
    return _chat(cid, user)


@app.get("/api/chats/{cid}")
async def get_chat(cid: str, user=Depends(auth.current_user)):
    c = _chat(cid, user)
    c["messages"] = [_msg_out(m) for m in db.q("SELECT * FROM messages WHERE chat_id = ? ORDER BY created_at", (cid,))]
    c["running"] = cid in RUNS
    if cid in RUNS and RUNS[cid].get("trace"):
        c["run"] = RUNS[cid]["trace"].snapshot()
    return c


def _msg_out(m: dict) -> dict:
    m = dict(m)
    m["tools"] = json.loads(m.get("tools") or "[]")
    m["attachments"] = json.loads(m.get("attachments") or "[]")
    try:
        m["reply_to"] = json.loads(m.get("reply_to") or "null")
    except ValueError:
        m["reply_to"] = None
    return m


@app.patch("/api/chats/{cid}")
async def update_chat(cid: str, body: ChatIn, user=Depends(auth.current_user)):
    c = _chat(cid, user)
    fields = {}
    if body.title is not None:
        fields["title"] = body.title.strip()[:120] or c["title"]
    if body.agent_id is not None:
        if not registry.agent(body.agent_id):
            raise HTTPException(400, "Такого агента нет")
        fields["agent_id"] = body.agent_id
    if body.engine_id is not None:
        fields["engine_id"] = _check_engine(body.engine_id, user)
    if body.project_id is not None:
        if body.project_id:
            _project(body.project_id, user)
        fields["project_id"] = body.project_id or None
    if body.pinned is not None:
        fields["pinned"] = 1 if body.pinned else 0
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.ex(f"UPDATE chats SET {sets} WHERE id = ?", (*fields.values(), cid))
    return _chat(cid, user)


@app.delete("/api/chats/{cid}")
async def delete_chat(cid: str, user=Depends(auth.current_user)):
    _chat(cid, user)
    run = RUNS.get(cid)
    if run:
        run["task"].cancel()
    db.ex("DELETE FROM chats WHERE id = ?", (cid,))
    return {"ok": True}


# ------------------------------------------------------------------ сборка запроса к ИИ

def _system_prompt(chat: dict, user: dict) -> str:
    reg = registry.load()
    agent = registry.agent(chat["agent_id"]) or {}
    root = config.MYDUET_DIR
    parts = []
    body = registry.agent_prompt(chat["agent_id"])
    if body:
        parts.append(body)
    else:
        parts.append("Ты личный ассистент Джавида. Отвечай по делу, на языке собеседника.")
    now = datetime.now().astimezone()
    parts.append(
        "## Где ты работаешь\n"
        f"- Сейчас {now:%Y-%m-%d %H:%M} ({now.tzname()}). Пользователь: {user['username']}.\n"
        f"- Ты отвечаешь в приложении My Duet, агент «{agent.get('title') or chat['agent_id']}».\n"
        f"- Набор агентов и навыков лежит в папке {root}. Реестр: {root / 'registry.json'}, "
        f"память: {root / 'memory'}.\n"
        "- Ответ показывается в чате с поддержкой Markdown."
    )
    skill_lines = []
    for sid in agent.get("skills") or []:
        s = registry.skill(sid)
        if s:
            skill_lines.append(f"- **{sid}** — {s['description']} Файл: {root / s['file']}")
    if skill_lines:
        parts.append("## Твои навыки\nКогда задача подходит под навык, сначала прочитай его файл и следуй ему.\n" + "\n".join(skill_lines))
    if chat["agent_id"] == "main-assistant":
        team = [f"- {a['id']} ({a['title']}, {a.get('department_title', '')}): {a['description']}"
                for a in reg.get("agents", []) if a["id"] != "main-assistant"]
        if team:
            parts.append(
                "## Команда подагентов\nИнструкция каждого — в файле из реестра (поле prompt_file). "
                "Если твой движок умеет запускать подагентов (delegate_task в Hermes, подагенты в Claude Code), "
                "отдавай им работу с их инструкцией как брифом.\n" + "\n".join(team)
            )
    if chat.get("project_id"):
        parts.append(_project_context(chat["project_id"]))
    return "\n\n".join(parts)


def _project_context(pid: str) -> str:
    p = db.q1("SELECT * FROM projects WHERE id = ?", (pid,))
    if not p:
        return ""
    out = [f"## Проект «{p['name']}»"]
    if p["description"]:
        out.append(p["description"])
    if p["instructions"]:
        out.append("### Инструкции проекта (выполняй их)\n" + p["instructions"])
    fl = db.q("SELECT * FROM project_files WHERE project_id = ? ORDER BY name", (pid,))
    if fl:
        out.append(f"### Файлы проекта\nПапка: {project_dir(pid)}. Если текста файла ниже нет или он обрезан, "
                   "прочитай файл сам по пути своими инструментами.")
        budget = config.PROJECT_CONTEXT_CHARS
        for f in fl:
            path = Path(f["stored_path"])
            line = f"- {f['name']} ({f['size']} байт) — {path}"
            text = files.extract_text(path, f["name"]) if f["text_chars"] else ""
            if text and budget > 0:
                piece = text[:budget]
                budget -= len(piece)
                cut = "" if len(piece) == len(text) else "\n[…текст обрезан, дальше читай файл по пути]"
                out.append(f"{line}\n<file name=\"{f['name']}\">\n{piece}{cut}\n</file>")
            else:
                out.append(line + ("" if text else " (текст не извлекается: картинка или бинарный файл)"))
    return "\n".join(out)


def _image_text(name: str, path: Path, d: dict) -> str:
    if d.get("ok") or d.get("text"):
        return (f"<image name=\"{name}\" path=\"{path}\" read_by=\"{d.get('model', '')}\">\n"
                f"[Ты эту картинку не видишь. Ниже её описание от модели для картинок, отвечай по нему.]\n"
                f"{d['text']}\n</image>")
    return (f"[картинка: {name}, путь: {path}. Прочитать её не получилось: {d.get('reason', 'ошибка')}. "
            f"Скажи пользователю об этом коротко, без технических подробностей, и предложи прислать фото ещё раз "
            f"через минуту. Не выдумывай, что на ней.]")


def _attachment_block(att: list[dict], include_images: bool, descs: dict | None = None) -> tuple[str, list[dict]]:
    """Текст вложений и список картинок (data URL) для последнего сообщения.
    descs — что приложение само прочитало на картинках этого сообщения (путь -> результат). У старых сообщений
    берётся сохранённое описание, если оно есть."""
    text_parts, images = [], []
    for a in att:
        path = Path(a.get("path", ""))
        if not path.exists():
            text_parts.append(f"[вложение {a['name']} не найдено]")
            continue
        if files.is_image(a["name"]):
            d = (descs or {}).get(str(path)) if include_images else vision.cached_description(path)
            if d:
                text_parts.append(_image_text(a["name"], path, d))
                continue
            if include_images:
                images.append({"type": "image_url", "image_url": {"url": files.image_data_url(path, a["name"])}})
            text_parts.append(f"[картинка: {a['name']}, путь: {path}]")
            continue
        t = files.extract_text(path, a["name"], limit=200_000)
        if t:
            text_parts.append(f"<attachment name=\"{a['name']}\" path=\"{path}\">\n{t}\n</attachment>")
        else:
            text_parts.append(f"[файл: {a['name']}, путь: {path}]")
    return "\n\n".join(text_parts), images


QUOTE_MAX = 4000


def _with_quote(m: dict) -> str:
    """Если пользователь ответил на конкретное сообщение — цитата идёт модели перед его текстом."""
    content = m.get("content") or ""
    try:
        rt = json.loads(m.get("reply_to") or "null")
    except ValueError:
        rt = None
    if m.get("role") != "user" or not isinstance(rt, dict) or not (rt.get("text") or "").strip():
        return content
    whose = "твоё сообщение (ассистента)" if rt.get("role") == "assistant" else "своё же сообщение"
    quoted = "\n".join("> " + line for line in rt["text"].strip().splitlines())
    return f"[Пользователь отвечает на {whose}, цитата:]\n{quoted}\n\n{content}".strip()


def _openai_messages(chat: dict, user: dict, history: list[dict], descs: dict | None = None) -> list[dict]:
    msgs = [{"role": "system", "content": _system_prompt(chat, user)}]
    last_user = max((i for i, m in enumerate(history) if m["role"] == "user"), default=-1)
    for i, m in enumerate(history):
        if m["role"] not in ("user", "assistant") or (m["role"] == "assistant" and not m["content"].strip()):
            continue
        att = json.loads(m.get("attachments") or "[]")
        content = _with_quote(m)
        if att and m["role"] == "user":
            block, images = _attachment_block(att, include_images=(i == last_user), descs=descs)
            content = (content + "\n\n" + block).strip()
            if images:
                msgs.append({"role": "user", "content": [{"type": "text", "text": content}] + images})
                continue
        if m["role"] == "assistant" and not config.HERMES_SEND_SESSION_ID:
            content = _tools_note(m) + content
        msgs.append({"role": m["role"], "content": content})
    return msgs


TOOLS_NOTE_MAX = 12


def _tools_note(m: dict) -> str:
    """Когда историю чата даёт приложение, Hermes не видит своих прошлых инструментов. Чтобы он помнил,
    что уже делал в этом чате, перед старым ответом идёт короткий список: какой инструмент и с чем (без вывода)."""
    try:
        tools = json.loads(m.get("tools") or "[]")
    except ValueError:
        return ""
    lines = []
    for t in tools if isinstance(tools, list) else []:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        d = " ".join(str(t.get("detail") or "").split())[:160]
        lines.append(f"- {t['name']}" + (f": {d}" if d else ""))
    if not lines:
        return ""
    more = f"\n- …и ещё {len(lines) - TOOLS_NOTE_MAX}" if len(lines) > TOOLS_NOTE_MAX else ""
    return "[В этом ответе ты уже делал (инструменты, без их вывода):\n" + "\n".join(lines[:TOOLS_NOTE_MAX]) + more + "]\n\n"


def _cc_prompt(chat: dict, history: list[dict], resume: bool) -> str:
    """Для Claude Code: при продолжении — только новое сообщение, иначе вся переписка текстом."""
    last = history[-1]
    att = json.loads(last.get("attachments") or "[]")
    block, _ = _attachment_block(att, include_images=False)
    new_text = (_with_quote(last) + ("\n\n" + block if block else "")).strip()
    earlier = [m for m in history[:-1] if m["role"] in ("user", "assistant") and m["content"].strip()]
    if resume or not earlier:
        return new_text
    lines = ["Это продолжение разговора из приложения. Предыдущая переписка:"]
    for m in earlier[-40:]:
        who = "Пользователь" if m["role"] == "user" else "Ассистент"
        lines.append(f"### {who}\n{_with_quote(m)}")
    lines.append("### Новое сообщение пользователя\n" + new_text)
    return "\n\n".join(lines)


# ------------------------------------------------------------------ отправка и поток ответа

class ReplyIn(BaseModel):
    id: str = ""
    role: str = ""
    text: str = ""


class SendIn(BaseModel):
    content: str = ""
    upload_ids: list[str] = []
    retry: bool = False
    reply_to: ReplyIn | None = None


async def _publish(run: dict, event: dict) -> None:
    for q in list(run["queues"]):
        await q.put(event)


async def _watchdog(run: dict) -> None:
    """Пока идёт ответ: раз в HEARTBEAT_SEC говорим окну «ещё работаю, шаг такой-то», а в журнал пишем тишину."""
    trace = run["trace"]
    while True:
        await asyncio.sleep(runlog.HEARTBEAT_SEC)
        trace.check_stall()
        await _publish(run, trace.snapshot())


async def _run_chat(chat: dict, user: dict, msg_id: str, run: dict) -> None:
    history = db.q("SELECT * FROM messages WHERE chat_id = ? AND id != ? ORDER BY created_at", (chat["id"], msg_id))
    engine = registry.engine(chat["engine_id"]) or registry.engine("")
    trace = run.get("trace") or runlog.RunLog(chat["id"], msg_id, user, engine)
    run["trace"] = trace
    trace.line(f"агент={chat.get('agent_id')} проект={chat.get('project_id') or '-'} сообщений в истории={len(history)}")
    dog = asyncio.create_task(_watchdog(run))
    text, tools, status, error = "", [], "done", ""
    last_save = time.time()
    try:
        if engine and engine.get("provider") == "claude-code":
            if user["role"] != "admin":
                raise RuntimeError("Claude Code по подписке доступен только владельцу подписки.")
            cwd = project_dir(chat["project_id"]) if chat.get("project_id") else config.DATA_DIR / "claude-code" / "chats" / chat["id"]
            resume_id = chat.get("cc_session_id") or ""
            attempt = 0
            while True:
                attempt += 1
                retry = False
                stream = engines.claude_stream(_cc_prompt(chat, history, bool(resume_id)), _system_prompt(chat, user),
                                               engine.get("model") or "", resume_id, cwd, trace=trace)
                async for ev in stream:
                    if ev["type"] == "error" and ev["message"].startswith("RESUME_FAILED:") and attempt == 1 and not text:
                        trace.line("старая сессия Claude Code не нашлась, начинаю новую")
                        resume_id = ""
                        db.ex("UPDATE chats SET cc_session_id = '' WHERE id = ?", (chat["id"],))
                        retry = True
                        break
                    text, tools, status, error = await _handle(ev, run, chat, text, tools, status, error)
                    if time.time() - last_save > 1.5:
                        _save_msg(msg_id, text, tools, "streaming")
                        last_save = time.time()
                if not retry:
                    break
        else:
            descs = await _read_images(history, engine, run, trace)
            msgs = _openai_messages(chat, user, history, descs)
            n_img = vision.has_images(msgs)
            img_since = time.time()
            if n_img:
                vs = vision.status()
                trace.line(f"картинок в сообщении: {n_img}; Hermes читает их моделью «{vs.get('primary') or 'по умолчанию'}», "
                           f"запасные: {', '.join(vs.get('chain') or []) or 'нет'}")
            try:
                async for ev in engines.hermes_stream(msgs, engine, chat["id"], user, trace=trace):
                    text, tools, status, error = await _handle(ev, run, chat, text, tools, status, error)
                    if time.time() - last_save > 1.5:
                        _save_msg(msg_id, text, tools, "streaming")
                        last_save = time.time()
            finally:
                if n_img:
                    _log_vision(trace, img_since)
                _log_prompt_size(trace, msgs, run.get("usage"))
    except asyncio.CancelledError:
        status = "stopped"
        trace.line(f"остановлено на шаге «{trace.step_name}»", 30)
    except Exception as exc:  # ответ не должен потеряться из-за ошибки
        status, error = "error", str(exc) or type(exc).__name__
        trace.line(f"сбой: {type(exc).__name__}: {exc}", 40)
        runlog.log.error(f"[{trace.id}] подробности сбоя", exc_info=True)
        await _publish(run, {"type": "error", "message": error})
    finally:
        dog.cancel()
        if run.get("extra_tools"):
            tools = run["extra_tools"] + tools
        trace.finish(status, error)
        if status == "error" and error and error not in text:
            text = (text + "\n\n" if text else "") + f"⚠️ {error}"
        _save_msg(msg_id, text, tools, status)
        try:
            usage.record(user, chat, engine, status, run.get("usage"))
        except Exception:  # учёт расхода не должен ломать ответ
            pass
        db.ex("UPDATE chats SET updated_at = ? WHERE id = ?", (db.now(), chat["id"]))
        await _publish(run, {"type": "end", "status": status, "message_id": msg_id})
        RUNS.pop(chat["id"], None)


async def _read_images(history: list[dict], engine: dict | None, run: dict, trace) -> dict:
    """Фото из нового сообщения читает само приложение: бесплатные модели OpenRouter по очереди.
    Модели (через Hermes) уходит текст-описание. Если основная модель сама видит картинки — фото идёт ей как есть."""
    mode = vision.in_app_mode()
    if mode == "off":
        return {}
    last = next((m for m in reversed(history) if m["role"] == "user"), None)
    if not last:
        return {}
    att = [a for a in json.loads(last.get("attachments") or "[]")
           if files.is_image(a.get("name", "")) and Path(a.get("path", "")).exists()]
    if not att:
        return {}
    e = engine or {}
    main_model = e.get("model") if e.get("model") and e.get("provider") not in ("hermes", "claude-code") else ""
    if not main_model:
        main_model = usage.hermes_default_model().get("model") or ""
    sees = await vision.model_sees_images(main_model)
    if mode == "auto" and sees:
        trace.line(f"картинки: основная модель {main_model} сама видит картинки, отправляю фото ей как есть")
        return {}
    key = usage.openrouter_key()[0]
    models = await vision.reader_models()
    trace.line(f"картинки: основная модель {main_model or 'неизвестна'} "
               f"{'картинки не видит' if sees is False else 'неизвестно, видит ли картинки'}; читаю фото сам, "
               f"бесплатные модели по очереди: {', '.join(models)}")
    out = {}
    for a in att:
        path = Path(a["path"])

        async def on_try(model, rnd, _name=a["name"]):
            ev = {"type": "tool", "name": "читаю картинку", "detail": f"{_name}: {model}" + (" (второй круг)" if rnd == 2 else "")}
            run.setdefault("extra_tools", []).append({"name": ev["name"], "detail": ev["detail"], "at": time.time()})
            trace.event(ev)
            await _publish(run, ev)

        res = await vision.describe_image(path, a["name"], last.get("content") or "", key=key, models=models,
                                          trace=trace, on_try=on_try)
        if res.get("ok"):
            vision._save_description(path, res["model"], res["text"])
        else:
            trace.line(f"картинка {a['name']} не прочитана: {res.get('reason')}", 40)
        out[str(path)] = res
    return out


def _log_prompt_size(trace, msgs: list[dict], ev: dict | None) -> None:
    """Сколько текста отправило приложение и сколько токенов насчитала модель. Большая разница — это не наша
    переписка, а то, что Hermes добавляет сам: свой системный промпт с инструментами и свою историю этого чата
    (с результатами инструментов), которую он хранит у себя и подставляет вместо присланной."""
    u = (ev or {}).get("usage") or {}
    pt = u.get("prompt_tokens") or u.get("input_tokens")
    if not isinstance(pt, (int, float)) or not pt:
        return
    sent = engines._msg_chars(msgs)
    est = int(sent / 3)  # грубо: ~3 символа на токен (русский текст)
    if pt > max(30000, est * 3):
        trace.line(f"размер запроса: приложение отправило ~{est} токенов ({sent} символов), модель получила {int(pt)}. "
                   f"Остальное добавил Hermes: его системный промпт с инструментами и его собственная история этого чата "
                   f"с результатами инструментов (HERMES_SEND_SESSION_ID=true в .env)", 30)


def _log_vision(trace, since: float) -> None:
    """Что Hermes делал с картинкой: ошибка основной модели, переход на запасную. Берём из его журнала."""
    try:
        got = vision.vision_log_lines(since)
    except Exception as exc:
        trace.line(f"журнал Hermes про картинки не прочитал: {type(exc).__name__}", 30)
        return
    if not got:
        trace.line("журнал Hermes: про картинки ошибок и переходов нет" if vision.hermes_log_path()
                   else "журнал Hermes (logs/agent.log) не нашёл, переходы на запасные модели не видны")
        return
    for ln in got:
        low = ln.lower()
        bad = any(w in low for w in ("exhausted", "failed", "error", " 503", " 429", "warning"))
        trace.line("Hermes (картинки): " + ln, 30 if bad else 20)


async def _handle(ev, run, chat, text, tools, status, error):
    t = ev["type"]
    if run.get("trace"):
        run["trace"].event(ev)
    if t == "delta":
        text += ev["text"]
    elif t == "tool":
        tools.append({"name": ev.get("name", ""), "detail": ev.get("detail", ""), "at": time.time()})
    elif t == "session":
        db.ex("UPDATE chats SET cc_session_id = ? WHERE id = ?", (ev["cc_session_id"], chat["id"]))
        return text, tools, status, error
    elif t == "usage":
        run["usage"] = ev
        return text, tools, status, error
    elif t == "cc_rate_limit":
        info = ev.get("info") or {}
        usage.kv_set("cc_rate_limit:" + str(info.get("rateLimitType") or "общий"), info)
        return text, tools, status, error
    elif t == "rate_limited":
        usage.kv_set("or_429", dict(ev.get("info") or {}, engine_id=chat.get("engine_id", "")))
        return text, tools, status, error
    elif t == "error":
        status, error = "error", ev["message"]
    elif t == "done":
        return text, tools, status, error
    await _publish(run, ev)
    return text, tools, status, error


def _save_msg(msg_id, text, tools, status):
    db.ex("UPDATE messages SET content = ?, tools = ?, status = ? WHERE id = ?",
          (text, json.dumps(tools, ensure_ascii=False), status, msg_id))


@app.post("/api/chats/{cid}/send")
async def send(cid: str, body: SendIn, user=Depends(auth.current_user)):
    chat = _chat(cid, user)
    if cid in RUNS:
        raise HTTPException(409, "В этом чате уже идёт ответ. Дождись или нажми «Стоп».")
    if body.retry:
        if not db.q1("SELECT id FROM messages WHERE chat_id = ? AND role = 'user'", (cid,)):
            raise HTTPException(400, "Нечего повторять")
        last = db.q1("SELECT * FROM messages WHERE chat_id = ? ORDER BY created_at DESC LIMIT 1", (cid,))
        if last and last["role"] == "assistant" and last["engine_id"] != "brief":
            db.ex("DELETE FROM messages WHERE id = ?", (last["id"],))
        # Сессию Claude Code начинаем заново с полной перепиской, чтобы не было старого ответа.
        db.ex("UPDATE chats SET cc_session_id = '' WHERE id = ?", (cid,))
        chat = _chat(cid, user)
    else:
        content = body.content.strip()
        atts = []
        for uid in body.upload_ids[:20]:
            u = db.q1("SELECT * FROM uploads WHERE id = ? AND user_id = ?", (uid, user["id"]))
            if u:
                atts.append({"id": u["id"], "name": u["name"], "size": u["size"], "path": u["stored_path"],
                             "is_image": files.is_image(u["name"])})
        if not content and not atts:
            raise HTTPException(400, "Пустое сообщение")
        reply = ""
        if body.reply_to and body.reply_to.text.strip():
            src = db.q1("SELECT id, role FROM messages WHERE id = ? AND chat_id = ?", (body.reply_to.id, cid)) if body.reply_to.id else None
            q = body.reply_to.text.strip()
            role = src["role"] if src else (body.reply_to.role if body.reply_to.role in ("user", "assistant") else "assistant")
            reply = json.dumps({"id": src["id"] if src else "", "role": role,
                                "text": q[:QUOTE_MAX] + ("…" if len(q) > QUOTE_MAX else "")}, ensure_ascii=False)
        db.ex(
            "INSERT INTO messages(id, chat_id, role, content, attachments, engine_id, agent_id, status, created_at, reply_to) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (db.new_id(), cid, "user", content, json.dumps(atts, ensure_ascii=False), chat["engine_id"], chat["agent_id"], "done", db.now(), reply),
        )
        if chat["title"] == "Новый чат":
            title = (content or atts[0]["name"]).replace("\n", " ")
            db.ex("UPDATE chats SET title = ? WHERE id = ?", (title[:60] + ("…" if len(title) > 60 else ""), cid))
    msg_id = db.new_id()
    db.ex(
        "INSERT INTO messages(id, chat_id, role, content, engine_id, agent_id, status, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (msg_id, cid, "assistant", "", chat["engine_id"], chat["agent_id"], "streaming", db.now() + 0.001),
    )
    queue: asyncio.Queue = asyncio.Queue()
    engine = registry.engine(chat["engine_id"]) or registry.engine("")
    run = {"queues": [queue], "trace": runlog.RunLog(cid, msg_id, user, engine)}
    RUNS[cid] = run
    # Ответ считается в фоне: если закрыть вкладку, он всё равно допишется и сохранится.
    run["task"] = asyncio.create_task(_run_chat(chat, user, msg_id, run))

    async def stream():
        yield json.dumps({"type": "start", "message_id": msg_id, "run_id": run["trace"].id}) + "\n"
        try:
            while True:
                ev = await queue.get()
                yield json.dumps(ev, ensure_ascii=False) + "\n"
                if ev["type"] == "end":
                    break
        finally:
            if queue in run["queues"]:
                run["queues"].remove(queue)

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/chats/{cid}/stop")
async def stop(cid: str, user=Depends(auth.current_user)):
    _chat(cid, user)
    run = RUNS.get(cid)
    if run:
        if run.get("trace"):
            run["trace"].line(f"нажали «Стоп» (шаг «{run['trace'].step_name}», тишина {run['trace'].idle():.0f}s)", 30)
        run["task"].cancel()
    return {"ok": True}


# ------------------------------------------------------------------ утренняя сводка (только владелец)

@app.get("/api/brief")
async def brief_status(user=Depends(auth.admin_user)):
    st = brief.status()
    st["mine"] = (brief.owner() or {}).get("id") == user["id"]
    st["history"] = brief.history(user)
    return st


@app.post("/api/brief/run")
async def brief_run(user=Depends(auth.admin_user)):
    if (brief.owner() or {}).get("id") != user["id"]:
        raise HTTPException(403, "Сводка собирается для владельца (BRIEF_USER или первый админ).")
    if not brief.STATE["running"]:
        t = asyncio.create_task(brief.run(force=True))
        BG.add(t)
        t.add_done_callback(BG.discard)
        await asyncio.sleep(0.05)
    return brief.status()


@app.post("/api/brief/seen")
async def brief_seen(user=Depends(auth.admin_user)):
    brief.mark_seen()
    return {"ok": True}


@app.post("/api/brief/check")
async def brief_check(user=Depends(auth.admin_user)):
    return await brief.check_sources()


@app.get("/api/brief/tasks")
async def brief_tasks(user=Depends(auth.admin_user)):
    p = config.MYDUET_DIR / "memory" / "tasks.md"
    text = p.read_text(encoding="utf-8-sig") if p.is_file() else ""
    return {"file": str(p), "found": p.is_file(), "text": text, "tasks": brief.parse_tasks(text)}


# ------------------------------------------------------------------ расход

@app.get("/api/usage")
async def usage_summary(period: str = "today", everyone: bool = False, user=Depends(auth.current_user)):
    everyone = everyone and user["role"] == "admin"
    out = usage.summary(user, period, everyone)
    out["is_admin"] = user["role"] == "admin"
    out["claude_code_enabled"] = config.CLAUDE_CODE_ENABLED and user["role"] == "admin"
    if user["role"] != "admin":
        out["claude_limits"] = []
    return out


@app.get("/api/usage/openrouter")
async def usage_openrouter(refresh: bool = False, user=Depends(auth.current_user)):
    st = await usage.openrouter_status(force=refresh)
    if user["role"] != "admin":
        # Гостю — только общий остаток бесплатных запросов, без денег аккаунта.
        return {"has_key": st.get("has_key"), "ok": st.get("ok"), "free_daily": st.get("free_daily"),
                "is_free_tier": st.get("is_free_tier")}
    return st


# ------------------------------------------------------------------ админка

class AgentIn(BaseModel):
    name: str
    description: str = ""
    title: str = ""
    department: str = "tasks"
    lead: str | None = None
    skills: list[str] = []
    engine: str = ""
    tools: str | None = None
    body: str = ""


class SkillIn(BaseModel):
    name: str
    description: str = ""
    engine: str = ""
    body: str = ""


@app.get("/api/admin/agents/{aid}")
async def admin_get_agent(aid: str, user=Depends(auth.admin_user)):
    return registry.read_agent(aid)


@app.post("/api/admin/agents")
async def admin_create_agent(body: AgentIn, user=Depends(auth.admin_user)):
    return registry.save_agent(None, body.model_dump())


@app.put("/api/admin/agents/{aid}")
async def admin_update_agent(aid: str, body: AgentIn, user=Depends(auth.admin_user)):
    return registry.save_agent(aid, body.model_dump(exclude_unset=False))


@app.delete("/api/admin/agents/{aid}")
async def admin_delete_agent(aid: str, user=Depends(auth.admin_user)):
    return {"log": registry.delete_item("agent", aid)}


@app.get("/api/admin/skills")
async def admin_list_skills(user=Depends(auth.admin_user)):
    return registry.load().get("skills", [])


@app.get("/api/admin/skills/{sid}")
async def admin_get_skill(sid: str, user=Depends(auth.admin_user)):
    return registry.read_skill(sid)


@app.post("/api/admin/skills")
async def admin_create_skill(body: SkillIn, user=Depends(auth.admin_user)):
    return registry.save_skill(None, body.model_dump())


@app.put("/api/admin/skills/{sid}")
async def admin_update_skill(sid: str, body: SkillIn, user=Depends(auth.admin_user)):
    return registry.save_skill(sid, body.model_dump())


@app.delete("/api/admin/skills/{sid}")
async def admin_delete_skill(sid: str, user=Depends(auth.admin_user)):
    return {"log": registry.delete_item("skill", sid)}


@app.get("/api/admin/history")
async def admin_history(file: str, user=Depends(auth.admin_user)):
    return registry.history(file)


class RestoreIn(BaseModel):
    file: str
    backup: str


@app.post("/api/admin/restore")
async def admin_restore(body: RestoreIn, user=Depends(auth.admin_user)):
    registry.restore(body.file, body.backup)
    return {"ok": True}


@app.get("/api/admin/history/view")
async def admin_history_view(backup: str, user=Depends(auth.admin_user)):
    p = (config.MYDUET_DIR / backup).resolve()
    if (config.MYDUET_DIR / ".history").resolve() not in p.parents or not p.exists():
        raise HTTPException(404, "Не найдено")
    return {"text": p.read_text(encoding="utf-8")}


class ActiveIn(BaseModel):
    id: str


@app.post("/api/admin/engines/active")
async def admin_set_active(body: ActiveIn, user=Depends(auth.admin_user)):
    return {"log": registry.set_active_engine(body.id)}


class EngineIn(BaseModel):
    id: str
    label: str = ""
    provider: str = "openrouter"
    model: str
    free: bool = False
    price_in: float = 0
    price_out: float = 0
    context: str = ""
    reasoning: bool = False
    note: str = ""


@app.post("/api/admin/engines")
async def admin_add_engine(body: EngineIn, user=Depends(auth.admin_user)):
    return {"log": registry.add_engine(body.model_dump())}


async def _safe(coro, fallback: dict, what: str) -> dict:
    """Одна часть «Состояния» не должна ронять всю вкладку: ошибка уходит в журнал и в ответ."""
    try:
        return await coro
    except Exception as exc:
        runlog.error(f"Состояние: {what} — {type(exc).__name__}: {exc}", exc=True)
        return dict(fallback, error=f"{type(exc).__name__}: {exc}"[:300])


async def _registry_check() -> dict:
    d = config.MYDUET_DIR
    if not d.is_dir():
        return {"ok": False, "dir": str(d), "log": f"Папка набора агентов не найдена: {d}. Укажи верный путь в MYDUET_DIR в файле .env."}
    ok, log = await asyncio.to_thread(registry.rebuild, True)
    return {"ok": ok, "log": log, "dir": str(d)}


@app.get("/api/admin/status")
async def admin_status(user=Depends(auth.admin_user)):
    hermes, claude, reg = await asyncio.gather(
        _safe(engines.hermes_status(), {"ok": False, "url": config.HERMES_URL, "mode": config.ENGINE_MODE}, "Hermes"),
        _safe(engines.claude_status(), {"enabled": config.CLAUDE_CODE_ENABLED, "found": False}, "Claude Code"),
        _safe(_registry_check(), {"ok": False, "dir": str(config.MYDUET_DIR), "log": ""}, "проверка набора"))
    if reg.get("error") and not reg.get("log"):
        reg["log"] = "Проверка набора упала: " + reg["error"]
    return {
        "hermes": hermes,
        "claude_code": claude,
        "registry": reg,
        "skills_sync_dir": config.HERMES_SKILLS_DIR,
        "vision": await _safe(asyncio.to_thread(vision.status), {"status": "не прочитал"}, "картинки"),
    }


@app.get("/vision/v1/models")
async def vision_proxy_models(request: Request):
    """Для Hermes: приложение как «модель для картинок» (auxiliary.vision.base_url)."""
    if not vision.check_token(request.headers.get("authorization", "")):
        return JSONResponse({"error": {"message": "bad key", "code": 401}}, status_code=401)
    return {"object": "list", "data": [{"id": vision.PROXY_MODEL, "object": "model", "owned_by": "my-duet"}]}


@app.post("/vision/v1/chat/completions")
async def vision_proxy_chat(request: Request):
    """Hermes присылает сюда картинки, которые агент смотрит сам (vision_analyze, скриншоты, видео).
    Приложение перебирает бесплатные модели OpenRouter по очереди и отвечает как обычная модель."""
    if not vision.check_token(request.headers.get("authorization", "")):
        return JSONResponse({"error": {"message": "My Duet: bad key for /vision", "code": 401}}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": {"message": "body is not JSON", "code": 400}}, status_code=400)
    active = [r.get("trace") for r in RUNS.values() if r.get("trace") is not None]
    trace = active[0] if len(active) == 1 else None  # если ответ идёт один — пишем попытки в его «Лог»
    status, out = await vision.proxy_chat(body if isinstance(body, dict) else {}, trace=trace)
    if status == 200 and isinstance(body, dict) and body.get("stream"):
        chunk = {"id": out["id"], "object": "chat.completion.chunk", "created": out["created"], "model": out["model"],
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": out["choices"][0]["message"]["content"]},
                              "finish_reason": "stop"}]}

        async def gen():
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")
    return JSONResponse(out, status_code=status)


@app.post("/api/admin/vision-fallback")
async def admin_vision_fallback(user=Depends(auth.admin_user)):
    """Кнопка в «Состоянии»: заново подобрать запасные модели для картинок и записать их в config.yaml Hermes."""
    res = await vision.ensure_fallback(force=True)
    return dict(res, **{k: v for k, v in vision.status().items() if k in ("chain", "primary", "provider", "proxy")})


@app.post("/api/admin/rebuild")
async def admin_rebuild(user=Depends(auth.admin_user)):
    ok, log = await asyncio.to_thread(registry.rebuild)
    registry._cache["mtime"] = None
    if not ok:
        raise HTTPException(400, log)
    return {"log": log}


@app.post("/api/admin/sync-skills")
async def admin_sync_skills(user=Depends(auth.admin_user)):
    """Копирует навыки набора в папку навыков Hermes (HERMES_SKILLS_DIR), чтобы Hermes видел их сам."""
    if not config.HERMES_SKILLS_DIR:
        raise HTTPException(400, "Впиши HERMES_SKILLS_DIR в .env, например ~/.hermes/skills/my-duet")
    dest = Path(config.HERMES_SKILLS_DIR).expanduser()
    src = config.MYDUET_DIR / "skills"
    count = 0
    for d in sorted(src.iterdir()):
        if (d / "SKILL.md").exists():
            shutil.copytree(d, dest / d.name, dirs_exist_ok=True)
            count += 1
    return {"copied": count, "to": str(dest)}


class UserIn(BaseModel):
    username: str
    password: str
    role: str = "user"


@app.get("/api/admin/users")
async def admin_users(user=Depends(auth.admin_user)):
    return db.q("SELECT id, username, role, created_at FROM users ORDER BY created_at")


@app.post("/api/admin/users")
async def admin_add_user(body: UserIn, user=Depends(auth.admin_user)):
    name = body.username.strip().lower()
    if not registry.valid_id(name.replace("_", "-").replace(".", "-")):
        raise HTTPException(400, "Логин: латиница и цифры")
    if len(body.password) < 8:
        raise HTTPException(400, "Пароль: не короче 8 символов")
    if db.q1("SELECT id FROM users WHERE username = ?", (name,)):
        raise HTTPException(400, "Такой логин уже есть")
    db.ex("INSERT INTO users(id, username, pw_hash, role, created_at) VALUES (?,?,?,?,?)",
          (db.new_id(), name, auth.hash_password(body.password), "admin" if body.role == "admin" else "user", db.now()))
    return {"ok": True}


@app.delete("/api/admin/users/{uid}")
async def admin_delete_user(uid: str, user=Depends(auth.admin_user)):
    if uid == user["id"]:
        raise HTTPException(400, "Себя удалить нельзя")
    db.ex("DELETE FROM users WHERE id = ?", (uid,))
    return {"ok": True}


# ------------------------------------------------------------------ журнал (логи)

@app.get("/api/admin/logs")
async def admin_logs(lines: int = 400, run: str = "", msg: str = "", level: str = "", user=Depends(auth.admin_user)):
    out = await asyncio.to_thread(runlog.tail, lines, run.strip(), msg.strip(), level)
    out["active"] = [dict(r["trace"].snapshot(), chat_id=cid) for cid, r in RUNS.items() if r.get("trace")]
    return out


@app.get("/api/admin/logs/download")
async def admin_logs_download(user=Depends(auth.admin_user)):
    out = await asyncio.to_thread(runlog.tail, 5000)
    name = "my-duet-log-" + datetime.now().strftime("%Y%m%d-%H%M") + ".txt"
    return StreamingResponse(
        iter([out["text"].encode("utf-8")]), media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/admin/logs/open")
async def admin_logs_open(user=Depends(auth.admin_user)):
    """Открыть папку с журналом в проводнике (только на этом компьютере, только Windows/macOS/Linux с рабочим столом)."""
    runlog.LOG_DIR.mkdir(parents=True, exist_ok=True)
    import os
    import subprocess
    import sys
    try:
        if sys.platform == "win32":
            os.startfile(str(runlog.LOG_DIR))  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(runlog.LOG_DIR)])
        else:
            subprocess.Popen(["xdg-open", str(runlog.LOG_DIR)])
    except Exception as exc:
        raise HTTPException(400, f"Не получилось открыть папку: {exc}. Путь: {runlog.LOG_DIR}")
    return {"ok": True, "dir": str(runlog.LOG_DIR)}


# ------------------------------------------------------------------ интерфейс

@app.get("/api/health")
async def health():
    return {"ok": True}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/{path:path}")
async def spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(404)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
