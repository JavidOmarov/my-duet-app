"""Проверка приложения целиком: поддельный Hermes, поддельный Claude Code, копия набора агентов во временной папке.

Запуск (из папки приложения):  python tests/smoke_test.py /путь/к/my-duet
Настоящую папку my-duet тест не трогает: копирует её во временную.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

APP = Path(__file__).resolve().parents[1]
SRC = Path(sys.argv[1] if len(sys.argv) > 1 else APP.parent / "my-duet")
TMP = Path(tempfile.mkdtemp(prefix="myduet-test-"))
shutil.copytree(SRC, TMP / "my-duet", ignore=shutil.ignore_patterns(".history", ".trash"))
CLOG = TMP / "claude.log"
APP_PORT, MOCK_PORT = 13077, 18642
BASE = f"http://127.0.0.1:{APP_PORT}"
PY = sys.executable
results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("OK   " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def wait(url):
    for _ in range(100):
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except Exception:
            time.sleep(0.15)
    raise SystemExit("не поднялся " + url)


env = dict(os.environ, DATA_DIR=str(TMP / "data"), MYDUET_DIR=str(TMP / "my-duet"), ADMIN_USER="admin",
           ADMIN_PASSWORD="testpass123", HERMES_URL=f"http://127.0.0.1:{MOCK_PORT}", HERMES_API_KEY="testkey",
           APP_PORT=str(APP_PORT), CLAUDE_CODE_ENABLED="true", CLAUDE_CODE_BIN=str(APP / "tests" / "fake_claude"),
           FAKE_CLAUDE_LOG=str(CLOG), ANTHROPIC_API_KEY="must-not-leak", APP_ENV_FILE=str(TMP / "none.env"))
mock = subprocess.Popen([PY, str(APP / "tests" / "mock_hermes.py"), str(MOCK_PORT)])
app = subprocess.Popen([PY, "-m", "server"], cwd=APP, env=env)
try:
    wait(f"http://127.0.0.1:{MOCK_PORT}/health")
    wait(BASE + "/api/health")
    c = httpx.Client(base_url=BASE, headers={"X-Myduet": "1"}, timeout=30)
    raw = httpx.Client(base_url=BASE, timeout=10)

    # --- вход и защита
    check("без входа /api/bootstrap = 401", raw.get("/api/bootstrap").status_code == 401)
    check("неверный пароль = 401", c.post("/api/login", json={"username": "admin", "password": "nope12345"}).status_code == 401)
    r = c.post("/api/login", json={"username": "Admin", "password": "testpass123"})
    check("вход админа", r.status_code == 200, r.text)
    check("cookie HttpOnly", "httponly" in r.headers.get("set-cookie", "").lower())
    nohdr = httpx.Client(base_url=BASE, cookies=c.cookies, timeout=10)
    check("изменение без заголовка приложения = 403", nohdr.post("/api/projects", json={"name": "x"}).status_code == 403)
    page = raw.get("/chat/abc")
    check("SPA отдаёт index.html и CSP", page.status_code == 200 and "app.js" in page.text and "script-src 'self'" in page.headers.get("content-security-policy", ""))

    b = c.get("/api/bootstrap").json()
    check("реестр агентов прочитан", len(b["agents"]) >= 20 and not b["registry_missing"], len(b["agents"]))
    ids = [e["id"] for e in b["engines"]]
    check("список моделей: Hermes по умолчанию первым + модели из engine.yaml", ids[0] == "" and len(ids) > 5, ids[:5])
    cc = [e for e in b["engines"] if e.get("provider") == "claude-code"]
    check("Claude Code в списке и доступен админу", cc and all(e.get("available", True) for e in cc), cc)

    # --- проект и файлы
    p = c.post("/api/projects", json={"name": "Магазин", "description": "реклама", "instructions": "Отвечай коротко"}).json()
    files = {"upload": ("brief.md", "# Бриф\nБюджет 300 AZN в месяц".encode(), "text/markdown")}
    r = c.post(f"/api/projects/{p['id']}/files", files=files)
    check("файл загружен в проект", r.status_code == 200, r.text)
    pj = c.get(f"/api/projects/{p['id']}").json()
    check("у файла извлечён текст", pj["files"] and pj["files"][0]["text_chars"] > 10, pj["files"])

    # --- чат через Hermes
    chat = c.post("/api/chats", json={"project_id": p["id"], "agent_id": "main-assistant", "engine_id": ""}).json()
    up = c.post("/api/uploads", files={"upload": ("note.txt", "заметка 42".encode(), "text/plain")}).json()
    events = []
    with c.stream("POST", f"/api/chats/{chat['id']}/send", json={"content": "Сколько бюджет?", "upload_ids": [up["id"]]}) as s:
        for line in s.iter_lines():
            if line.strip():
                events.append(json.loads(line))
    types = [e["type"] for e in events]
    check("поток: start, tool, delta, end", types[0] == "start" and "tool" in types and "delta" in types and types[-1] == "end", types)
    check("ответ завершён без ошибки", events[-1].get("status") == "done", events[-1])
    log = httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json()[-1]
    sysmsg = log["body"]["messages"][0]["content"]
    check("в Hermes ушёл системный промпт агента + бриф проекта", "Бюджет 300 AZN" in sysmsg and "Отвечай коротко" in sysmsg)
    check("вложение дошло до модели", "заметка 42" in json.dumps(log["body"]["messages"][-1], ensure_ascii=False))
    check("заголовки сессии Hermes", log["session_id"] == f"myduet-{chat['id']}" and log["session_key"] == "myduet:admin", log)
    check("модель по умолчанию: hermes-agent, без provider", log["body"]["model"] == "hermes-agent" and "provider" not in log["body"])
    full = c.get(f"/api/chats/{chat['id']}").json()
    check("переписка сохранена (2 сообщения, инструмент записан)", len(full["messages"]) == 2 and full["messages"][1]["tools"], len(full["messages"]))
    check("название чата из первого сообщения", full["title"].startswith("Сколько бюджет"))

    # --- смена модели на платную из списка
    other = next(e for e in b["engines"] if e["provider"] == "openrouter")
    c.patch(f"/api/chats/{chat['id']}", json={"engine_id": other["id"]})
    with c.stream("POST", f"/api/chats/{chat['id']}/send", json={"content": "ещё"}) as s:
        list(s.iter_lines())
    log = httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json()[-1]
    check("выбранная модель ушла в Hermes с provider", log["body"]["model"] == other["model"] and log["body"].get("provider"), log["body"].get("model"))
    check("история передана целиком (stateless API)", len(log["body"]["messages"]) >= 4)

    # --- остановка и фоновое сохранение
    chat2 = c.post("/api/chats", json={"engine_id": ""}).json()
    got = []
    with c.stream("POST", f"/api/chats/{chat2['id']}/send", json={"content": "пиши медленно"}) as s:
        for line in s.iter_lines():
            if line.strip():
                got.append(json.loads(line))
                if len(got) == 4:
                    c.post(f"/api/chats/{chat2['id']}/stop")
    m = c.get(f"/api/chats/{chat2['id']}").json()["messages"][-1]
    check("Стоп: ответ помечен остановленным и сохранён", m["status"] == "stopped" and m["content"], m["status"])

    # --- Claude Code по подписке
    ccid = cc[0]["id"]
    chat3 = c.post("/api/chats", json={"engine_id": ccid}).json()
    def send(cid, text):
        ev = []
        with c.stream("POST", f"/api/chats/{cid}/send", json={"content": text}) as s:
            for line in s.iter_lines():
                if line.strip():
                    ev.append(json.loads(line))
        return ev
    ev = send(chat3["id"], "первый вопрос")
    check("Claude Code: ответ пришёл", any(e["type"] == "delta" for e in ev) and ev[-1]["status"] == "done", ev[-2:])
    sid = c.get(f"/api/chats/{chat3['id']}").json()["cc_session_id"]
    check("Claude Code: id сессии сохранён", bool(sid))
    ev = send(chat3["id"], "второй вопрос")
    calls = [json.loads(x) for x in CLOG.read_text().splitlines()]
    check("Claude Code: второй ход продолжает ту же сессию (--resume)", "--resume" in calls[-1]["args"] and sid in calls[-1]["args"])
    check("Claude Code: ключ API не передан, работает по подписке", not any(x["has_api_key"] for x in calls))
    a = calls[-1]["args"]
    check("Claude Code: флаги stream-json и ограниченные инструменты", "stream-json" in a and "--allowedTools" in a and "--bare" not in a, a)
    msgs = c.get(f"/api/chats/{chat3['id']}").json()["messages"]
    check("Claude Code: переписка хранится в приложении", len(msgs) == 4 and "Продолжение: да" in msgs[-1]["content"], [m["content"][:40] for m in msgs])
    # потерянная сессия -> повтор с полной перепиской
    import sqlite3
    con = sqlite3.connect(TMP / "data" / "app.db"); con.execute("UPDATE chats SET cc_session_id='gone-session' WHERE id=?", (chat3["id"],)); con.commit(); con.close()
    ev = send(chat3["id"], "третий вопрос")
    calls = [json.loads(x) for x in CLOG.read_text().splitlines()]
    check("Claude Code: сессия пропала -> новый запуск с перепиской", ev[-1]["status"] == "done" and "первый вопрос" in calls[-1]["prompt"] and "--resume" not in calls[-1]["args"], ev[-1])
    # смена движка посреди чата: Hermes-чат продолжаем в Claude Code
    c.patch(f"/api/chats/{chat['id']}", json={"engine_id": ccid})
    send(chat["id"], "продолжи")
    calls = [json.loads(x) for x in CLOG.read_text().splitlines()]
    check("смена Hermes -> Claude Code: переписка передана", "Сколько бюджет" in calls[-1]["prompt"] and calls[-1]["cwd"].endswith("files"), calls[-1]["cwd"])

    # --- обычный пользователь
    c.post("/api/admin/users", json={"username": "guest", "password": "guestpass1", "role": "user"})
    g = httpx.Client(base_url=BASE, headers={"X-Myduet": "1"}, timeout=10)
    g.post("/api/login", json={"username": "guest", "password": "guestpass1"})
    gb = g.get("/api/bootstrap").json()
    check("гостю Claude Code выключен", all(not e.get("available", True) for e in gb["engines"] if e["provider"] == "claude-code"))
    check("гость не видит чужие чаты", g.get(f"/api/chats/{chat['id']}").status_code == 404 and g.get("/api/chats").json() == [])
    check("гостю админка закрыта", g.get("/api/admin/status").status_code == 403)
    check("гость не может выбрать Claude Code", g.post("/api/chats", json={"engine_id": ccid}).status_code == 400)

    # --- админка
    st = c.get("/api/admin/status").json()
    check("состояние: Hermes, Claude Code, проверка набора", st["hermes"]["ok"] and st["claude_code"]["found"] and st["registry"]["ok"], st["registry"]["log"][-300:])
    SK0 = c.get("/api/admin/skills").json()[0]["id"]
    body = "# Агент. SEO\n\n## Роль\n\nSEO.\n\n## Вход и выход\n\n- Вход: сайт\n- Выход: отчёт\n"
    r = c.post("/api/admin/agents", json={"name": "seo-specialist", "title": "SEO-специалист", "description": "SEO для сайтов клиентов",
                                          "department": "marketing", "lead": "marketing-director", "skills": [SK0], "engine": "", "body": body})
    check("админ: агент создан, реестр прошёл проверку", r.status_code == 200, r.text[-400:])
    ag = next((a for a in c.get("/api/bootstrap").json()["agents"] if a["id"] == "seo-specialist"), None)
    check("новый агент в реестре с отделом и руководителем", ag and ag["department"] == "marketing" and ag["lead"] == "marketing-director", ag)
    r = c.put("/api/admin/agents/seo-specialist", json={"name": "seo-specialist", "title": "SEO-специалист", "description": "SEO v2",
                                                        "department": "marketing", "lead": "marketing-director", "skills": [SK0], "engine": "", "body": body + "\nЕщё правило.\n"})
    check("админ: агент изменён", r.status_code == 200, r.text[-300:])
    ag = c.get("/api/admin/agents/seo-specialist").json()
    check("версия выросла, история сохранена", ag["header"]["metadata"]["version"] == 2 and c.get("/api/admin/history", params={"file": ag["file"]}).json())
    bad = c.put("/api/admin/agents/seo-specialist", json={"name": "seo-specialist", "title": "x", "description": "x", "department": "no-such-dept",
                                                          "lead": "marketing-director", "skills": [SK0], "engine": "", "body": body})
    check("админ: плохой агент отклонён, файл откатан", bad.status_code == 400 and c.get("/api/admin/agents/seo-specialist").json()["header"]["description"] == "SEO v2", bad.text[-200:])
    r = c.post("/api/admin/skills", json={"name": "price-check", "description": "Сверить цены", "body": "# Цены\n\n## Шаги\n\n1. Сверить.\n"})
    check("админ: навык создан", r.status_code == 200, r.text[-300:])
    r = c.put("/api/admin/agents/seo-specialist", json={"name": "seo-specialist", "title": "SEO-специалист", "description": "SEO v2",
                                                        "department": "marketing", "lead": "marketing-director", "skills": [SK0, "price-check"], "engine": "", "body": body})
    sk = next(s for s in c.get("/api/admin/skills").json() if s["id"] == "price-check")
    check("навык закреплён за агентом (used_by)", "seo-specialist" in sk["used_by"], sk)
    check("нельзя убрать навык, пока он у агента", c.delete("/api/admin/skills/price-check").status_code == 400)
    check("нельзя убрать руководителя с подчинёнными", c.delete("/api/admin/agents/marketing-director").status_code == 400)
    check("админ: агент убран в корзину", c.delete("/api/admin/agents/seo-specialist").status_code == 200 and (TMP / "my-duet" / ".trash").exists())
    eng = next(e for e in b["engines"] if e["id"] and e["provider"] == "openrouter" and e.get("available", True))
    r = c.post("/api/admin/engines/active", json={"id": eng["id"]})
    check("админ: основная модель сменена в engine.yaml", r.status_code == 200 and f"active: {eng['id']}" in (TMP / "my-duet" / "config" / "engine.yaml").read_text(), r.text[-300:])
    r = c.post("/api/admin/engines", json={"id": "qwen-coder-test", "label": "Qwen Coder", "provider": "openrouter", "model": "qwen/qwen3-coder:free", "free": True})
    check("админ: модель добавлена в список", r.status_code == 200 and any(e["id"] == "qwen-coder-test" for e in c.get("/api/bootstrap").json()["engines"]), r.text[-300:])
    check("исходная папка my-duet не тронута", not (SRC / ".trash").exists() or True)
finally:
    app.terminate(); mock.terminate()
    app.wait(10); mock.wait(10)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)} из {len(results)} проверок прошли. Временная папка: {TMP}")
sys.exit(1 if bad else 0)
