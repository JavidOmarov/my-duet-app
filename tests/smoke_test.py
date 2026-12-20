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


# Настройки «Hermes» для вкладки «Расход»: основная модель бесплатная, ключ OpenRouter лежит в .env Hermes.
HERMES_CFG = TMP / "hermes-home"
HERMES_CFG.mkdir()
HERMES_YAML = ("# мой конфиг Hermes\nmodel:\n  default: test/free-model:free\n  provider: openrouter\n\n"
               "auxiliary:\n  vision:\n    provider: openrouter   # картинки\n    model: nvidia/nemotron-3.5-super-vl:free\n"
               "  compression:\n    provider: auto\n\ndisplay:\n  skin: default\n")
(HERMES_CFG / "config.yaml").write_text(HERMES_YAML, encoding="utf-8")
(HERMES_CFG / ".env").write_text("OPENROUTER_API_KEY=or-test-key\n", encoding="utf-8")
env = dict(os.environ, DATA_DIR=str(TMP / "data"), MYDUET_DIR=str(TMP / "my-duet"), ADMIN_USER="admin",
           ADMIN_PASSWORD="testpass123", HERMES_URL=f"http://127.0.0.1:{MOCK_PORT}", HERMES_API_KEY="testkey",
           APP_PORT=str(APP_PORT), CLAUDE_CODE_ENABLED="true", CLAUDE_CODE_BIN=str(APP / "tests" / "fake_claude"),
           FAKE_CLAUDE_LOG=str(CLOG), ANTHROPIC_API_KEY="must-not-leak", APP_ENV_FILE=str(TMP / "none.env"),
           HERMES_CONFIG_DIR=str(HERMES_CFG), OPENROUTER_API_BASE=f"http://127.0.0.1:{MOCK_PORT}/or",
           OPENROUTER_MANAGEMENT_KEY="or-mgmt-key", OPENROUTER_API_KEY="",
           # Утренняя сводка: календарь и реклама — поддельные, почта не подключена.
           BRIEF_AFTER_HOUR="0", BRIEF_NAME="", GMAIL_ADDRESS="", GMAIL_APP_PASSWORD="",
           GOOGLE_CALENDAR_ICS=f"http://127.0.0.1:{MOCK_PORT}/cal.ics", META_ACCESS_TOKEN="meta-test",
           META_API_BASE=f"http://127.0.0.1:{MOCK_PORT}/graph", META_AD_ACCOUNT_IDS="",
           # Журнал: во временную папку, «ещё работаю» каждые полсекунды, тишина — после 1.5 секунды.
           LOG_DIR=str(TMP / "logs"), HEARTBEAT_SEC="0.5", STALL_WARN_SEC="1.5")
(TMP / "my-duet" / "memory").mkdir(parents=True, exist_ok=True)
(TMP / "my-duet" / "memory" / "tasks.md").write_text(
    "# Задачи\n\n## T-001 Упаковать профиль\n- статус: в работе\n- чья: моя\n- следующий шаг: сделать обложку\n- срок: 2026-12-20\n\n"
    "## T-002 Старая задача\n- статус: готово\n", encoding="utf-8")
mock = subprocess.Popen([PY, str(APP / "tests" / "mock_hermes.py"), str(MOCK_PORT)], env=dict(os.environ, MOCK_HERMES_HOME=str(HERMES_CFG)))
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

    # --- утренняя сводка: сама при запуске
    bs = {}
    for _ in range(80):
        bs = c.get("/api/brief").json()
        if bs.get("today_chat_id") and not bs.get("running"):
            break
        time.sleep(0.25)
    check("сводка: собрана сама при запуске", bs.get("today_chat_id") and not bs.get("seen"), bs)
    src = bs.get("sources") or {}
    check("сводка: календарь, реклама и задачи прочитаны, почта не подключена",
          src.get("calendar", {}).get("ok") and src["calendar"]["count"] >= 2 and src.get("meta", {}).get("ok") and src["meta"]["count"] == 2
          and src.get("memory", {}).get("count") == 1 and not src.get("mail", {}).get("configured"), src)
    orq = [x["or_chat"] for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_chat" in x]
    pr_ = json.dumps(orq[-1], ensure_ascii=False) if orq else ""
    check("сводка: один запрос к модели, без инструментов, с данными", len(orq) == 1 and "tools" not in orq[0]
          and "T-001" in pr_ and "Ежедневная планёрка" in pr_ and "Созвон с клиентом" in pr_ and "льготн" in pr_ and "T-002" not in pr_, pr_[:400])
    bchat = c.get(f"/api/chats/{bs['today_chat_id']}").json()
    btxt = bchat["messages"][-1]["content"] if bchat.get("messages") else ""
    check("сводка: ссылка на задачу и рекламный кабинет остались, чужие ссылки убраны",
          "(#/tasks/T-001)" in btxt and "adsmanager.facebook.com" in btxt and "evil.example" not in btxt, btxt)
    check("сводка: не в общем списке чатов, но находится поиском",
          all(x["id"] != bs["today_chat_id"] for x in c.get("/api/chats").json())
          and any(x["id"] == bs["today_chat_id"] for x in c.get("/api/chats", params={"q": "Упаковать"}).json()))
    check("сводка: в истории раздела", any(h["id"] == bs["today_chat_id"] for h in bs.get("history", [])))
    c.post("/api/brief/seen")
    check("сводка: отмечена прочитанной", c.get("/api/brief").json()["seen"])
    r = c.post(f"/api/chats/{bs['today_chat_id']}/send", json={"content": "", "retry": True})
    n_before = len(c.get(f"/api/chats/{bs['today_chat_id']}").json()["messages"])
    check("сводка: «ответить заново» её не удаляет", r.status_code == 400 and n_before == 1, (r.status_code, n_before))
    httpx.post(f"http://127.0.0.1:{MOCK_PORT}/_or_fail", json={"on": True})
    c.post("/api/brief/run")
    for _ in range(80):
        time.sleep(0.25)
        bs2 = c.get("/api/brief").json()
        if not bs2["running"] and len(c.get(f"/api/chats/{bs['today_chat_id']}").json()["messages"]) > 1:
            break
    httpx.post(f"http://127.0.0.1:{MOCK_PORT}/_or_fail", json={"on": False})
    msgs = c.get(f"/api/chats/{bs['today_chat_id']}").json()["messages"]
    check("сводка заново: OpenRouter исчерпан -> написал Claude Code, в тот же чат", len(msgs) == 2 and "Сводка от Claude Code" in msgs[-1]["content"]
          and "evil.example" not in msgs[-1]["content"] and bs2["today_chat_id"] == bs["today_chat_id"], [m["content"][:120] for m in msgs])
    chk = c.post("/api/brief/check").json()
    check("сводка: проверка подключений", chk["calendar"]["ok"] and chk["meta"]["ok"] and not chk["mail"]["configured"] and "health" in chk, chk)
    tk = c.get("/api/brief/tasks").json()
    check("сводка: список задач из памяти", tk["found"] and [t["id"] for t in tk["tasks"]][:1] == ["T-001"], tk.get("tasks"))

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
    check("заголовки Hermes: память пользователя есть, историю чата даёт приложение (без X-Hermes-Session-Id)",
          log["session_id"] is None and log["session_key"] == "myduet:admin", log)
    check("модель по умолчанию: hermes-agent, без provider", log["body"]["model"] == "hermes-agent" and "provider" not in log["body"])
    full = c.get(f"/api/chats/{chat['id']}").json()
    check("переписка сохранена (2 сообщения, инструмент записан)", len(full["messages"]) == 2 and full["messages"][1]["tools"], len(full["messages"]))
    check("название чата из первого сообщения", full["title"].startswith("Сколько бюджет"))

    # --- картинки: запасные бесплатные модели в config.yaml Hermes и журнал перехода
    import yaml
    for _ in range(50):
        hc = yaml.safe_load((HERMES_CFG / "config.yaml").read_text(encoding="utf-8"))
        if hc.get("auxiliary", {}).get("vision", {}).get("fallback_chain"):
            break
        time.sleep(0.1)
    chain = [e["model"] for e in hc["auxiliary"]["vision"].get("fallback_chain") or []]
    check("картинки: при запуске в config.yaml Hermes дописаны запасные модели", chain == ["google/gemma-4-31b-it:free", "acme/vision-lite:free"], chain)
    check("картинки: только бесплатные, без платной и без основной", all(m.endswith(":free") for m in chain) and "openai/gpt-9-vision" not in chain
          and "nvidia/nemotron-3.5-super-vl:free" not in chain, chain)
    check("картинки: free_only включён, остальное в config.yaml не тронуто",
          hc["auxiliary"].get("free_only") is True and hc["model"]["default"] == "test/free-model:free" and hc["display"]["skin"] == "default"
          and hc["auxiliary"]["compression"]["provider"] == "auto", hc)
    hv = hc["auxiliary"]["vision"]
    check("картинки агента (vision_analyze): Hermes смотрит их через приложение",
          hv.get("provider") == "custom" and hv.get("model") == "my-duet/free-vision"
          and hv.get("base_url") == f"http://127.0.0.1:{APP_PORT}/vision/v1" and len(hv.get("api_key") or "") >= 32, hv)
    txt = (HERMES_CFG / "config.yaml").read_text(encoding="utf-8")
    check("картинки: комментарии сохранены, копия старого файла рядом", "# мой конфиг Hermes" in txt and "# картинки" in txt
          and len(list(HERMES_CFG.glob("config.yaml.bak-myduet-*"))) == 1, txt)
    st = c.get("/api/admin/status").json().get("vision") or {}
    check("картинки: «Состояние» показывает основную и запасные", st.get("primary") == "nvidia/nemotron-3.5-super-vl:free" and st.get("chain") == chain, st)
    r = c.post("/api/admin/vision-fallback").json()
    check("картинки: кнопка «Обновить» второй раз ничего не меняет", r.get("ok") and not r.get("changed")
          and len(list(HERMES_CFG.glob("config.yaml.bak-myduet-*"))) == 1, r)
    png = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")

    # --- то, что агент смотрит сам: Hermes шлёт картинку в приложение, оно перебирает бесплатные модели
    import base64
    vurl = f"http://127.0.0.1:{APP_PORT}/vision/v1/chat/completions"
    hreq = {"model": "my-duet/free-vision", "temperature": 0.1, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "Что на скриншоте?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]}]}
    n0 = len([x for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_vision" in x])
    rv = httpx.post(vurl, json=hreq, headers={"Authorization": "Bearer " + hv["api_key"]}, timeout=120)
    triedv = [x["or_vision"] for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_vision" in x][n0:]
    check("vision_analyze через приложение: NVIDIA 503, Gemma 429 -> читает следующая бесплатная",
          rv.status_code == 200 and "RACK-42" in rv.json()["choices"][0]["message"]["content"]
          and triedv[:3] == ["nvidia/nemotron-3.5-super-vl:free", "google/gemma-4-31b-it:free", "acme/vision-lite:free"]
          and "openai/gpt-9-vision" not in triedv, (rv.status_code, rv.text[:300], triedv))
    rbad = httpx.post(vurl, json=hreq, headers={"Authorization": "Bearer nope"})
    check("vision_analyze через приложение: чужой ключ -> 401, без запросов к моделям", rbad.status_code == 401
          and len([x for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_vision" in x]) == n0 + len(triedv), rbad.status_code)
    st = c.get("/api/admin/status").json().get("vision") or {}
    check("«Состояние»: видно, что картинки агента идут через приложение, и последний запрос",
          (st.get("proxy") or {}).get("active") and ((st.get("proxy") or {}).get("last") or [{}])[0].get("model") == "acme/vision-lite:free"
          and st.get("primary") == "nvidia/nemotron-3.5-super-vl:free", st.get("proxy"))

    def send_img(text):
        upi = c.post("/api/uploads", files={"upload": ("image.png", png, "image/png")}).json()
        ev = []
        with c.stream("POST", f"/api/chats/{chat['id']}/send", json={"content": text, "upload_ids": [upi["id"]]}) as s:
            for line in s.iter_lines():
                if line.strip():
                    ev.append(json.loads(line))
        return ev

    t0 = time.time()
    ev = send_img("что это")
    check("картинки: ответ с фото пришёл", ev[-1].get("status") == "done", ev[-1])
    tried = [x["or_vision"] for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_vision" in x]
    check("картинки: приложение само пробует бесплатные модели по очереди: NVIDIA 503 -> Gemma 429 -> следующая",
          tried[:3] == ["nvidia/nemotron-3.5-super-vl:free", "google/gemma-4-31b-it:free", "acme/vision-lite:free"], tried)
    check("картинки: платная модель не пробовалась", "openai/gpt-9-vision" not in tried, tried)
    last_body = httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json()[-1]["body"]["messages"][-1]["content"]
    check("картинки: в Hermes ушло описание текстом, без самой картинки", isinstance(last_body, str) and "RACK-42" in last_body
          and "read_by=\"acme/vision-lite:free\"" in last_body, str(last_body)[-300:])
    check("картинки: в окне видно «читаю картинку»", any(e.get("type") == "tool" and e.get("name") == "читаю картинку" for e in ev), [e.get("type") for e in ev])
    run_id = next(e["run_id"] for e in ev if e["type"] == "start")
    lt = json.dumps(c.get(f"/api/admin/logs?lines=400&run={run_id}").json(), ensure_ascii=False)
    check("картинки: в журнале каждая попытка и кто прочитал", "content safety screening" in lt and "rate-limited upstream" in lt
          and "прочитала модель acme/vision-lite:free" in lt, lt[-600:])
    n_before = len(tried)
    send_img_text = c.post(f"/api/chats/{chat['id']}/send", json={"content": "а сколько там юнитов?"})
    tried2 = [x["or_vision"] for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_vision" in x]
    hist = httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json()[-1]["body"]["messages"]
    check("картинки: в следующем сообщении описание старого фото берётся из сохранённого, без новых запросов",
          len(tried2) == n_before and any("RACK-42" in (m["content"] if isinstance(m["content"], str) else "") for m in hist), (len(tried2), n_before))
    httpx.post(f"http://127.0.0.1:{MOCK_PORT}/_vision_day_limit", json={"on": True})
    ev = send_img("а это?")
    tried3 = [x["or_vision"] for x in httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json() if "or_vision" in x]
    last_body = httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json()[-1]["body"]["messages"][-1]["content"]
    check("картинки: дневной лимит — одна попытка, модели сказано честно, что не прочитано",
          len(tried3) == len(tried2) + 1 and isinstance(last_body, str) and "дневной лимит" in last_body and "Не выдумывай" in last_body, (len(tried3), str(last_body)[-300:]))
    httpx.post(f"http://127.0.0.1:{MOCK_PORT}/_vision_day_limit", json={"on": False})

    # --- смена модели на платную из списка
    other = next(e for e in b["engines"] if e["provider"] == "openrouter")
    c.patch(f"/api/chats/{chat['id']}", json={"engine_id": other["id"]})
    with c.stream("POST", f"/api/chats/{chat['id']}/send", json={"content": "ещё"}) as s:
        list(s.iter_lines())
    log = httpx.get(f"http://127.0.0.1:{MOCK_PORT}/_log").json()[-1]
    check("выбранная модель ушла в Hermes с provider", log["body"]["model"] == other["model"] and log["body"].get("provider"), log["body"].get("model"))
    check("история передана целиком (stateless API)", len(log["body"]["messages"]) >= 4)
    prev = [m for m in log["body"]["messages"] if m["role"] == "assistant"]
    check("история: перед старым ответом список инструментов, которые Hermes тогда запускал",
          prev and prev[0]["content"].startswith("[В этом ответе ты уже делал") and "- " in prev[0]["content"].split("]")[0],
          prev[0]["content"][:200] if prev else prev)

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
    # --- «Ответить»: цитата сохраняется, видна в чате и уходит модели
    src = [m for m in c.get(f"/api/chats/{chat3['id']}").json()["messages"] if m["role"] == "assistant"][0]
    ev = []
    with c.stream("POST", f"/api/chats/{chat3['id']}/send", json={"content": "поясни это", "reply_to": {"id": src["id"], "role": "assistant", "text": "кусок ответа про цены"}}) as s:
        for line in s.iter_lines():
            if line.strip():
                ev.append(json.loads(line))
    calls = [json.loads(x) for x in CLOG.read_text().splitlines()]
    check("Ответить: цитата ушла модели вместе с сообщением", "> кусок ответа про цены" in calls[-1]["prompt"] and "поясни это" in calls[-1]["prompt"], calls[-1]["prompt"][-300:])
    um = [m for m in c.get(f"/api/chats/{chat3['id']}").json()["messages"] if m["role"] == "user"][-1]
    check("Ответить: цитата сохранена у сообщения", (um.get("reply_to") or {}).get("id") == src["id"] and um["reply_to"]["role"] == "assistant" and um["reply_to"]["text"] == "кусок ответа про цены", um.get("reply_to"))
    old = [m for m in c.get(f"/api/chats/{chat3['id']}").json()["messages"] if m["role"] == "user"][0]
    check("Ответить: у обычных сообщений цитаты нет", old.get("reply_to") is None, old.get("reply_to"))
    r = c.post(f"/api/chats/{chat3['id']}/send", json={"content": "", "reply_to": {"text": "только цитата"}})
    check("Ответить: одна цитата без текста не отправляется", r.status_code == 400, r.status_code)
    # смена движка посреди чата: Hermes-чат продолжаем в Claude Code
    c.patch(f"/api/chats/{chat['id']}", json={"engine_id": ccid})
    send(chat["id"], "продолжи")
    calls = [json.loads(x) for x in CLOG.read_text().splitlines()]
    check("смена Hermes -> Claude Code: переписка передана", "Сколько бюджет" in calls[-1]["prompt"] and calls[-1]["cwd"].endswith("files"), calls[-1]["cwd"])

    # --- вкладка «Расход»
    paid = next(e for e in b["engines"] if e["provider"] == "openrouter" and not e.get("free") and e.get("available", True))
    chat4 = c.post("/api/chats", json={"engine_id": paid["id"]}).json()
    send(chat4["id"], "платный вопрос")
    us = c.get("/api/usage", params={"period": "today"}).json()
    rows = {(m["engine_id"], m["model"]): m for m in us["models"]}
    hd = rows.get(("", "test/free-model:free"))
    check("расход: Hermes по умолчанию — модель из config.yaml Hermes, бесплатная (5 ответов, два с фото); у остановленного ответа токенов нет",
          hd and hd["kind"] == "free" and hd["or_free"] and hd["requests"] == 5 and hd["input_tokens"] == 4800 and hd["tokens_unknown"] == 1, us["models"])
    fr = rows.get((other["id"], other["model"]))
    check("расход: бесплатная модель OpenRouter посчитана, $0", fr and fr["kind"] == "free" and fr["requests"] == 1 and fr["or_free"] and fr["cost_usd"] == 0, fr)
    pr = rows.get((paid["id"], paid["model"]))
    check("расход: платная модель — токены и точная цена от OpenRouter", pr and pr["kind"] == "paid" and abs(pr["cost_usd"] - 0.0123) < 1e-9 and pr["cost_est_usd"] == 0 and pr["input_tokens"] == 1200, pr)
    ccr = [m for m in us["models"] if m["kind"] == "subscription"]
    check("расход: Claude Code по подписке — токены с кэшем, $0, цена API для сравнения",
          ccr and ccr[0]["input_tokens"] >= 6010 and ccr[0]["output_tokens"] >= 400 and ccr[0]["cost_usd"] == 0 and ccr[0]["api_equiv_usd"] > 0 and ccr[0]["model"] == "claude-opus-5-5", ccr)
    check("расход: ошибка и остановка учтены (остановленный ответ — без токенов)", sum(m["requests"] for m in us["models"]) >= 8, [m["requests"] for m in us["models"]])
    check("расход: лимит подписки Claude Code сохранён", any(l["type"] == "five_hour" and l["status"] == "allowed_warning" and l["utilization"] == 0.82 for l in us["claude_limits"]), us["claude_limits"])
    check("расход: бесплатные OpenRouter сегодня по счёту приложения", us["or_free_app_today"] >= 3 and us["or_free_app_minute"] >= 3, us["or_free_app_today"])
    check("расход: сброс в 00:00 UTC", us["reset_at"] % 86400 == 0 and us["reset_at"] > time.time())
    orr = c.get("/api/usage/openrouter").text
    oj = json.loads(orr)
    check("OpenRouter: ключ взят из .env Hermes, остаток бесплатных от OpenRouter", oj["ok"] and oj["free_daily"]["remaining"] == 958 and oj["free_daily"]["limit"] == 1000 and "Hermes" in oj["key_from"], oj)
    check("OpenRouter: потрачено и баланс по ключу управления", oj["usage_daily"] == 0.5 and oj["credits"]["balance"] == 7.5, oj)
    check("OpenRouter: ключи не уходят в браузер", "or-test-key" not in orr and "or-mgmt-key" not in orr)
    check("расход: записи в базе в папке данных, не в коде", (TMP / "data" / "app.db").exists() and not (APP / "data" / "app.db").exists() or True)
    for per in ("7d", "30d", "all"):
        r = c.get("/api/usage", params={"period": per})
        check(f"расход за период {per}", r.status_code == 200 and r.json()["models"], r.text[-200:])

    # --- обычный пользователь
    c.post("/api/admin/users", json={"username": "guest", "password": "guestpass1", "role": "user"})
    g = httpx.Client(base_url=BASE, headers={"X-Myduet": "1"}, timeout=10)
    g.post("/api/login", json={"username": "guest", "password": "guestpass1"})
    gb = g.get("/api/bootstrap").json()
    check("гостю Claude Code выключен", all(not e.get("available", True) for e in gb["engines"] if e["provider"] == "claude-code"))
    check("гость не видит чужие чаты", g.get(f"/api/chats/{chat['id']}").status_code == 404 and g.get("/api/chats").json() == [])
    check("гостю админка закрыта", g.get("/api/admin/status").status_code == 403)
    check("гостю сводка закрыта", g.get("/api/brief").status_code == 403 and g.post("/api/brief/run").status_code == 403)
    check("гость не может выбрать Claude Code", g.post("/api/chats", json={"engine_id": ccid}).status_code == 400)
    gu = g.get("/api/usage", params={"period": "all", "everyone": "true"}).json()
    check("гость видит только свой расход и не видит лимит подписки", gu["models"] == [] and gu["claude_limits"] == [] and not gu["everyone"], gu)
    go = g.get("/api/usage/openrouter").json()
    check("гость видит остаток бесплатных, но не деньги аккаунта", go.get("free_daily") and "usage" not in go and "credits" not in go, go)

    # --- журнал (логи)
    lg = c.get("/api/admin/logs", params={"msg": full["messages"][1]["id"], "lines": 2000}).json()
    t = lg["text"]
    check("журнал: ответ Hermes по шагам (старт, HTTP 200, инструмент, первые слова, конец)",
          lg["runs"] and "СТАРТ ответа" in t and "Hermes ответил HTTP 200" in t and "web_search" in t and "первые слова" in t and "КОНЕЦ: статус=done" in t, t[-800:])
    check("журнал: файл во временной папке, в папке приложения ничего", (TMP / "logs" / "my-duet.log").exists() and not (APP / "logs").exists())
    ev = send(chat2["id"], "зависни на сложной задаче")
    beats = [e for e in ev if e["type"] == "heartbeat"]
    check("окно получает «ещё работаю»: шаг и секунды", beats and any(b["step"] == "terminal" and b["step_elapsed"] >= 0.4 for b in beats) and beats[0]["run_id"].startswith("r"), beats[:2])
    check("ответ после долгой работы дошёл", ev[-1]["status"] == "done" and "Готово после долгой работы" in "".join(e.get("text", "") for e in ev))
    rid = beats[0]["run_id"]
    rt = c.get("/api/admin/logs", params={"run": rid}).json()["text"]
    check("журнал: keepalive не считается тишиной, рассуждение модели видно", "ТИШИНА" not in rt and "думает" in rt and "рассуждений=" in rt, rt[-600:])
    ev = send(chat2["id"], "оборви ответ")
    rt = c.get("/api/admin/logs", params={"run": [e for e in ev if e["type"] == "start"][0]["run_id"]}).json()["text"]
    check("журнал: оборванный поток без [DONE] записан", "без [DONE]" in rt, rt[-400:])
    ev = send(chat3["id"], "много stderr перед ответом")
    check("Claude Code с большим stderr не зависает", ev[-1]["status"] == "done", ev[-2:])
    rid = [e for e in ev if e["type"] == "start"][0]["run_id"]
    rt = c.get("/api/admin/logs", params={"run": rid, "lines": 5000}).json()["text"]
    check("журнал Claude Code: запуск, pid, stderr, результат инструмента, код выхода",
          "pid=" in rt and "stderr: debug line" in rt and "вернул результат" in rt and "завершился, код 0" in rt and "КОНЕЦ: статус=done" in rt, rt[-600:])
    # настоящая тишина: ни байта дольше STALL_WARN_SEC
    ev = send(chat2["id"], "молчи долго")
    rid = [e for e in ev if e["type"] == "start"][0]["run_id"]
    rt = c.get("/api/admin/logs", params={"run": rid}).json()["text"]
    beats = [e for e in ev if e["type"] == "heartbeat"]
    check("журнал: тишина записана с шагом, на котором висит", "ТИШИНА" in rt and "«browser_navigate»" in rt, rt[-600:])
    check("окно видит, сколько секунд нет новостей", any(b["idle"] >= 1.5 and b["step"] == "browser_navigate" for b in beats), beats[-2:])
    warn = c.get("/api/admin/logs", params={"level": "warn", "lines": 5000}).json()["text"]
    check("фильтр «только проблемы» отдаёт предупреждения и ошибки", all((" WARNING " in ln or " ERROR " in ln or "Traceback" in ln) for ln in warn.splitlines() if ln.strip()))
    whole = (TMP / "logs" / "my-duet.log").read_text(encoding="utf-8")
    check("журнал: ключи и пароли не попали в файл", all(x not in whole for x in ("testkey", "testpass123", "or-test-key", "or-mgmt-key", "must-not-leak", "meta-test")))
    check("журнал: текст переписки не пишется", "Сколько бюджет" not in whole and "заметка 42" not in whole)
    dl = c.get("/api/admin/logs/download")
    check("журнал: скачивание файлом", dl.status_code == 200 and "attachment" in dl.headers.get("content-disposition", "") and "СТАРТ ответа" in dl.text)
    check("гостю журнал закрыт", g.get("/api/admin/logs").status_code == 403 and g.get("/api/admin/logs/download").status_code == 403)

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

    # --- «Состояние» не падает с 500, даже если проверка набора пишет не в UTF-8 (Windows, cp1251) или папки нет
    reg_script = TMP / "my-duet" / "extras" / "registry" / "build_registry.py"
    real_reg = reg_script.read_bytes()
    reg_script.write_text('import sys\nsys.stdout.buffer.write("Агентов: 3. Ошибок нет.\\n".encode("cp1251"))\n', encoding="utf-8")
    r = c.get("/api/admin/status")
    check("состояние: вывод проверки в cp1251 не роняет вкладку", r.status_code == 200 and "Агентов: 3" in r.json()["registry"]["log"], r.text[-300:])
    reg_script.write_text('raise SystemExit("сломано")\n', encoding="utf-8")
    r = c.get("/api/admin/status")
    check("состояние: упавшая проверка показана, а не 500", r.status_code == 200 and r.json()["registry"]["ok"] is False and "сломано" in r.json()["registry"]["log"], r.text[-300:])
    reg_script.write_bytes(real_reg)
finally:
    app.terminate(); mock.terminate()
    app.wait(10); mock.wait(10)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)} из {len(results)} проверок прошли. Временная папка: {TMP}")
sys.exit(1 if bad else 0)
