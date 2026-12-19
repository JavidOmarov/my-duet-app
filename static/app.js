/* My Duet — интерфейс. Без сборки: обычный JS, библиотеки marked и DOMPurify лежат в static/vendor. */
(() => {
  "use strict";

  // ------------------------------------------------------------ утилиты
  const $app = document.getElementById("app");
  const S = {
    me: null, agents: [], engines: [], departments: {}, defaultEngine: "", projects: [], chats: [],
    search: "", sideOpen: false, collapsed: false, current: null, running: null,
    draft: { text: "", uploads: [], agent: "main-assistant", engine: null, project: null },
    paidOk: new Set(),
  };

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "style") el.setAttribute("style", v);
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "html") el.innerHTML = v;
      else if (k in el && typeof v !== "string") el[k] = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: { "X-Myduet": "1" }, credentials: "same-origin" };
    if (opts.body instanceof FormData) init.body = opts.body;
    else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
    const r = await fetch(path, init);
    if (r.status === 401 && !path.startsWith("/api/login")) { S.me = null; renderLogin(); throw new Error("Нужно войти"); }
    if (opts.raw) return r;
    const ct = r.headers.get("content-type") || "";
    const data = ct.includes("json") ? await r.json() : await r.text();
    if (!r.ok) throw new Error((data && data.detail) ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `Ошибка ${r.status}`);
    return data;
  }

  // Копирование, которое работает и в браузере, и в окне программы (pywebview):
  // 1) буфер браузера, 2) старый способ через скрытое поле, 3) буфер Windows через окно программы.
  async function copyText(text, okMsg = "Скопировано") {
    text = String(text ?? "");
    let ok = false;
    try { if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); ok = true; } } catch (e) { ok = false; }
    if (!ok) {
      const ta = document.createElement("textarea");
      ta.value = text; ta.setAttribute("readonly", "");
      ta.style.cssText = "position:fixed;top:0;left:-9999px;opacity:0";
      document.body.append(ta); ta.focus(); ta.select();
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      ta.remove();
    }
    if (!ok && window.pywebview && window.pywebview.api && window.pywebview.api.copy_text) {
      try { ok = !!(await window.pywebview.api.copy_text(text)); } catch (e) { ok = false; }
    }
    toast(ok ? okMsg : "Не получилось скопировать. Выдели текст мышкой и нажми Ctrl+C.", ok ? 2600 : 5000);
    return ok;
  }

  function toast(text, ms = 2600) {
    const t = h("div", { class: "toast" }, text);
    document.body.append(t);
    setTimeout(() => t.remove(), ms);
  }

  function dialog({ title, text, ok = "Да", cancel = "Отмена", danger = false, body = null }) {
    return new Promise((resolve) => {
      const close = (v) => { ov.remove(); resolve(v); };
      const ov = h("div", { class: "overlay", onclick: (e) => { if (e.target === ov) close(false); } },
        h("div", { class: "dialog" },
          h("h3", {}, title), text ? h("p", {}, text) : null, body,
          h("div", { class: "btn-row", style: "justify-content:flex-end" },
            cancel ? h("button", { class: "btn", onclick: () => close(false) }, cancel) : null,
            h("button", { class: "btn " + (danger ? "danger" : "primary"), onclick: () => close(true) }, ok))));
      document.body.append(ov);
    });
  }

  function md(text) {
    const html = DOMPurify.sanitize(marked.parse(text || "", { gfm: true, breaks: true }), { ADD_ATTR: ["target"] });
    const div = h("div", { class: "md", html });
    div.querySelectorAll("pre").forEach((pre) => {
      const b = h("button", { class: "copy-code", onclick: async () => { const ok = await copyText(pre.innerText.replace(/Копировать$/, "")); if (ok) { b.textContent = "Скопировано"; setTimeout(() => (b.textContent = "Копировать"), 1500); } } }, "Копировать");
      pre.append(b);
    });
    div.querySelectorAll("a").forEach((a) => {
      if ((a.getAttribute("href") || "").startsWith("#/")) return; // ссылки внутри приложения (задачи, сводка)
      a.target = "_blank"; a.rel = "noopener noreferrer";
    });
    return div;
  }

  const fmtSize = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + " МБ" : n > 1024 ? Math.round(n / 1024) + " КБ" : n + " Б";
  const fmtDate = (ts) => new Date(ts * 1000).toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const agentById = (id) => S.agents.find((a) => a.id === id);
  const engineById = (id) => S.engines.find((e) => e.id === (id || ""));
  // ------------------------------------------------------------ «ещё работаю»: время ответа и текущий шаг
  const fmtClock = (sec) => { sec = Math.max(0, Math.floor(sec)); return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0"); };
  // info: { t0, step, stepT0, lastAt } (мс по часам браузера)
  function runStatusEl(info) {
    const el = h("div", { class: "run-status" });
    el._info = info;
    paintRunStatus(el);
    return el;
  }
  function paintRunStatus(el) {
    const i = el._info; if (!i) return;
    const now = Date.now();
    const idle = i.lastAt ? (now - i.lastAt) / 1000 : 0;
    let t = "⏱ " + fmtClock((now - i.t0) / 1000);
    if (i.step) t += " · сейчас: " + i.step + (i.stepT0 ? " (" + fmtClock((now - i.stepT0) / 1000) + ")" : "");
    el.classList.toggle("stalled", idle >= 60);
    if (idle >= 60) t += " · нет новостей от модели " + fmtClock(idle) + ". Если так и висит, нажми «Стоп» и пришли лог" + (i.runId ? " (ответ " + i.runId + ")" : "") + ": Админка → Логи";
    el.textContent = t;
  }
  setInterval(() => document.querySelectorAll(".run-status").forEach(paintRunStatus), 1000);
  // Снимок с сервера (heartbeat) -> info для строки статуса
  function infoFromBeat(hb, base) {
    const at = Date.now();
    const i = base || {};
    i.t0 = at - (hb.elapsed || 0) * 1000;
    i.step = hb.step; i.stepT0 = at - (hb.step_elapsed || 0) * 1000;
    i.lastAt = at - (hb.idle || 0) * 1000; i.runId = hb.run_id || i.runId;
    return i;
  }

  async function showMsgLog(msgId) {
    let r;
    try { r = await api("/api/admin/logs?lines=2000&msg=" + encodeURIComponent(msgId)); } catch (e) { return toast(e.message, 5000); }
    const text = r.text || "Для этого ответа строк в журнале нет (журнал появился в новой версии, старые ответы в нём не записаны).";
    const pre = h("pre", { class: "log", style: "max-height:60vh" }, text);
    const ok = await dialog({ title: "Лог ответа" + (r.runs.length ? " " + r.runs.join(", ") : ""), body: h("div", {}, h("p", { class: "status-note" }, "Файл: " + r.file), pre), ok: "Скопировать", cancel: "Закрыть" });
    if (ok) copyText(text, "Скопировано. Пришли это мне.");
  }

  const engineLabel = (e) => !e ? "?" : e.label + (e.provider === "hermes" || e.provider === "claude-code" ? "" : e.free ? " · бесплатно" : ` · $${e.price_in}/$${e.price_out}`);

  // ------------------------------------------------------------ вход
  async function renderLogin() {
    let warning = null;
    try { warning = (await api("/api/setup")).warning; } catch (e) { /* ignore */ }
    const err = h("div", { class: "err" });
    const user = h("input", { autocomplete: "username", placeholder: "логин", value: "" });
    const pass = h("input", { type: "password", autocomplete: "current-password", placeholder: "пароль" });
    const submit = async (e) => {
      e.preventDefault(); err.textContent = "";
      try { await api("/api/login", { method: "POST", body: { username: user.value, password: pass.value } }); await boot(); }
      catch (ex) { err.textContent = ex.message; }
    };
    $app.replaceChildren(h("div", { class: "login" },
      h("form", { class: "box", onsubmit: submit },
        h("div", { class: "logo" }, h("img", { src: "/static/icon.svg", alt: "" })),
        h("h1", {}, "My Duet"),
        warning ? h("div", { class: "notice warn" }, warning) : null,
        h("div", { class: "field" }, h("label", {}, "Логин"), user),
        h("div", { class: "field" }, h("label", {}, "Пароль"), pass),
        err,
        h("button", { class: "btn primary", style: "width:100%", type: "submit" }, "Войти"))));
    user.focus();
  }

  // ------------------------------------------------------------ загрузка
  async function boot() {
    try {
      const b = await api("/api/bootstrap");
      Object.assign(S, { me: b.me, agents: b.agents, engines: b.engines, departments: b.departments,
        defaultEngine: b.default_engine, projects: b.projects, registryMissing: b.registry_missing, myduetDir: b.myduet_dir });
      if (S.draft.engine === null) S.draft.engine = b.default_engine;
      await loadChats();
      route();
      if (S.me.role === "admin") checkBrief();
    } catch (e) {
      if (e.message !== "Нужно войти") toast(e.message);
    }
  }

  async function loadChats() {
    S.chats = await api("/api/chats" + (S.search ? "?q=" + encodeURIComponent(S.search) : ""));
  }

  async function refreshProjects() { S.projects = await api("/api/projects"); }

  window.addEventListener("hashchange", route);

  function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

  function route() {
    if (!S.me) return;
    S.sideOpen = false;
    const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
    const [a, b, c] = parts;
    if (a === "chat" && b) return viewChat(b);
    if (a === "projects") return viewProjects();
    if (a === "project" && b) return viewProject(b);
    if (a === "admin" && S.me.role === "admin") {
      if (b === "agent" && c) return viewAgentEditor(c);
      if (b === "skill" && c) return viewSkillEditor(c);
      return viewAdmin(b || "tree");
    }
    if (a === "settings") return viewSettings();
    if (a === "usage") return viewUsage(b || "today");
    if (a === "brief" && S.me.role === "admin") return viewBrief();
    if (a === "tasks" && S.me.role === "admin") return viewTasks(b);
    return viewNew(b && a === "new" ? b : null);
  }

  // ------------------------------------------------------------ каркас
  function shell(mainEl, active) {
    const list = h("div", { class: "chat-list" });
    const fill = () => {
      list.replaceChildren(...(S.chats.length ? S.chats.map((c) => h("a", {
        class: "chat-item" + (S.current && S.current.id === c.id ? " active" : ""), href: "#/chat/" + c.id,
      }, c.pinned ? h("span", { class: "pin", title: "Закреплён" }, "●") : null, h("span", { class: "t" }, c.title),
        c.project_name ? h("span", { class: "p" }, c.project_name) : null)) : [h("div", { class: "status-note", style: "padding:8px 10px" }, S.search ? "Ничего не нашёл" : "Чатов пока нет")]));
    };
    fill();
    let tm;
    const search = h("input", { placeholder: "Поиск по чатам", value: S.search, oninput: (e) => {
      clearTimeout(tm); tm = setTimeout(async () => { S.search = e.target.value.trim(); await loadChats(); fill(); }, 250);
    } });
    const nav = (label, hash, key, icon) => h("button", { class: "nav-btn" + (active === key ? " active" : ""), onclick: () => go(hash) }, h("span", {}, icon), label);
    const side = h("aside", { class: "side" },
      h("div", { class: "side-top" },
        h("div", { class: "brand" }, h("img", { src: "/static/icon.svg", alt: "" }), "My Duet"),
        h("button", { class: "icon-btn", title: "Свернуть", onclick: () => { S.collapsed = !S.collapsed; shellEl.classList.toggle("collapsed", S.collapsed); } }, "⟨")),
      h("div", { class: "side-nav" },
        h("button", { class: "nav-btn primary", onclick: () => { S.draft.project = null; go("#/"); } }, "+ Новый чат"),
        S.me.role === "admin" ? nav("Сводка", "#/brief", "brief", "☀") : null,
        nav("Проекты", "#/projects", "projects", "▦"),
        nav("Расход", "#/usage", "usage", "◔"),
        S.me.role === "admin" ? nav("Агенты и админка", "#/admin", "admin", "⚙") : null),
      h("div", { class: "side-search" }, search),
      h("div", { class: "side-label" }, "Недавние"),
      list,
      h("div", { class: "side-foot" },
        h("div", { class: "avatar" }, (S.me.username || "?")[0]),
        h("div", { class: "who" }, S.me.username, h("small", {}, S.me.role === "admin" ? "админ" : "пользователь")),
        h("button", { class: "icon-btn", title: "Настройки", onclick: () => go("#/settings") }, "☰")));
    const scrim = h("div", { class: "only-mobile", style: "position:fixed;inset:0;z-index:20;background:rgba(0,0,0,.25);display:" + (S.sideOpen ? "block" : "none"), onclick: () => toggleSide(false) });
    const shellEl = h("div", { class: "shell" + (S.collapsed ? " collapsed" : "") + (S.sideOpen ? " side-open" : "") }, side, scrim, mainEl);
    function toggleSide(v) { S.sideOpen = v; shellEl.classList.toggle("side-open", v); scrim.style.display = v ? "block" : "none"; }
    shellEl.toggleSide = toggleSide;
    $app.replaceChildren(shellEl);
    return shellEl;
  }

  function topbar(title, extra = [], bordered = false) {
    return h("div", { class: "topbar" + (bordered ? " bordered" : "") },
      h("button", { class: "icon-btn only-mobile", title: "Меню", onclick: () => document.querySelector(".shell").toggleSide(true) }, "☰"),
      S.collapsed ? h("button", { class: "icon-btn", title: "Показать панель", onclick: () => { S.collapsed = false; document.querySelector(".shell").classList.remove("collapsed"); } }, "⟩") : null,
      h("h1", {}, title), ...extra);
  }

  // ------------------------------------------------------------ выбор агента и модели
  function agentSelect(value, onchange) {
    const sel = h("select", { class: "pill-select", title: "Агент", onchange: (e) => onchange(e.target.value) });
    const byDept = {};
    for (const a of S.agents) (byDept[a.department] = byDept[a.department] || []).push(a);
    for (const [dept, items] of Object.entries(byDept)) {
      const g = h("optgroup", { label: S.departments[dept] || dept });
      for (const a of items) g.append(h("option", { value: a.id, selected: a.id === value }, `${a.number}. ${a.title}`));
      sel.append(g);
    }
    if (!S.agents.length) sel.append(h("option", { value: "main-assistant" }, "Главный ассистент"));
    return sel;
  }

  function engineSelect(value, onchange) {
    const sel = h("select", { class: "pill-select", title: "Модель" });
    const GROUP_TITLES = { nvidia: "NVIDIA", claude: "Claude", gpt: "OpenAI (GPT)", other: "Другие" };
    const groups = [["Hermes", (e) => e.provider === "hermes"], ["Claude Code (твоя подписка)", (e) => e.provider === "claude-code"]];
    const seen = [];
    for (const e of S.engines) if (e.provider !== "hermes" && e.provider !== "claude-code" && !e.restricted && !seen.includes(e.group || "other")) seen.push(e.group || "other");
    for (const g of seen) groups.push([GROUP_TITLES[g] || g, (e) => e.provider !== "hermes" && e.provider !== "claude-code" && !e.restricted && (e.group || "other") === g]);
    for (const [label, test] of groups) {
      const items = S.engines.filter(test);
      if (!items.length) continue;
      const g = h("optgroup", { label });
      for (const e of items) g.append(h("option", { value: e.id, selected: e.id === (value || ""), disabled: e.available === false, title: e.why_off || e.note || "" }, engineLabel(e) + (e.available === false ? " (выкл.)" : "")));
      sel.append(g);
    }
    let prev = value || "";
    sel.addEventListener("change", async (ev) => {
      const e = engineById(ev.target.value);
      if (e && !e.free && e.provider !== "hermes" && !S.paidOk.has(e.id)) {
        const ok = await dialog({ title: "Платная модель", text: `${e.label}\nЦена: $${e.price_in} за 1 млн токенов на входе и $${e.price_out} на выходе. Деньги спишутся с баланса OpenRouter.\n${e.note || ""}`, ok: "Выбрать" });
        if (!ok) { sel.value = prev; return; }
        S.paidOk.add(e.id);
      }
      if (e && e.provider === "claude-code" && !S.paidOk.has(e.id)) {
        await dialog({ title: "Claude Code по твоей подписке", text: "Ответы пойдут через программу Claude Code на этом компьютере, под твоим собственным входом. Расходуются лимиты твоей подписки Claude. Приложение твой вход и токены не трогает.", ok: "Понятно", cancel: null });
        S.paidOk.add(e.id);
      }
      prev = ev.target.value;
      onchange(ev.target.value);
    });
    return sel;
  }

  // ------------------------------------------------------------ композер
  const snippet = (t, n = 220) => { t = String(t || "").replace(/\s+/g, " ").trim(); return t.length > n ? t.slice(0, n) + "…" : t; };

  function composer({ onSend, onStop, running, disabled, placeholder, uploads, quote, onClearQuote }) {
    const chips = h("div", { class: "chips" });
    const quoteBar = quote ? h("div", { class: "reply-bar" },
      h("div", { class: "grow" },
        h("div", { class: "reply-label" }, "↪ Ответ на " + (quote.role === "user" ? "твоё сообщение" : "сообщение ассистента")),
        h("div", { class: "reply-text" }, snippet(quote.text, 300))),
      h("button", { class: "icon-btn", title: "Не отвечать на это сообщение (Esc)", onclick: () => onClearQuote && onClearQuote() }, "✕")) : null;
    const ta = h("textarea", { rows: 1, placeholder: placeholder || "Напиши сообщение…", value: S.draft.text });
    const fileIn = h("input", { type: "file", multiple: true, class: "hidden" });
    const sendBtn = h("button", { class: "send-btn" + (running ? " stop" : ""), title: running ? "Стоп" : "Отправить (Enter)" }, running ? "■" : "↑");
    const autosize = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 260) + "px"; };
    const drawChips = () => {
      chips.replaceChildren(...uploads.map((u, i) => h("span", { class: "chip" }, (u.is_image ? "🖼 " : "📄 ") + u.name, u.pending ? " …" : "",
        h("button", { title: "Убрать", onclick: () => { uploads.splice(i, 1); drawChips(); } }, "✕"))));
      chips.classList.toggle("hidden", !uploads.length);
      sync();
    };
    const sync = () => { sendBtn.disabled = !running && (disabled || (!ta.value.trim() && !uploads.length) || uploads.some((u) => u.pending)); };
    const addFiles = async (list) => {
      for (const f of list) {
        const item = { name: f.name, pending: true, is_image: /^image\//.test(f.type) };
        uploads.push(item); drawChips();
        try {
          const fd = new FormData(); fd.append("upload", f);
          Object.assign(item, await api("/api/uploads", { method: "POST", body: fd }), { pending: false });
        } catch (e) { uploads.splice(uploads.indexOf(item), 1); toast(e.message); }
        drawChips();
      }
    };
    const send = () => {
      if (running) return onStop();
      if (sendBtn.disabled) return;
      const text = ta.value.trim();
      const ids = uploads.filter((u) => u.id).map((u) => u.id);
      const atts = uploads.slice();
      ta.value = ""; S.draft.text = ""; uploads.length = 0; drawChips(); autosize();
      onSend(text, ids, atts);
    };
    ta.addEventListener("input", () => { S.draft.text = ta.value; autosize(); sync(); });
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && window.innerWidth > 820) { e.preventDefault(); send(); }
      else if (e.key === "Escape" && quote && onClearQuote) { e.preventDefault(); onClearQuote(); }
    });
    ta.addEventListener("paste", (e) => { const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); addFiles(fs); } });
    fileIn.addEventListener("change", () => { addFiles([...fileIn.files]); fileIn.value = ""; });
    sendBtn.addEventListener("click", send);
    const box = h("div", { class: "composer" }, quoteBar, chips, ta,
      h("div", { class: "row" },
        h("button", { class: "icon-btn", title: "Прикрепить файл", onclick: () => fileIn.click() }, "📎"), fileIn,
        h("span", { class: "slot-a" }), h("span", { class: "slot-b" }), h("span", { class: "slot-c" }),
        h("span", { class: "grow" }), sendBtn));
    box.addFiles = addFiles;
    box.focus = () => setTimeout(() => ta.focus(), 30);
    drawChips(); setTimeout(autosize, 0);
    return box;
  }

  function enableDrop(target, box) {
    let hint = null, depth = 0;
    target.addEventListener("dragenter", (e) => { if (![...e.dataTransfer.types].includes("Files")) return; depth++; if (!hint) { hint = h("div", { class: "drop-hint" }, "Отпусти, чтобы прикрепить"); document.body.append(hint); } });
    target.addEventListener("dragleave", () => { if (--depth <= 0 && hint) { hint.remove(); hint = null; depth = 0; } });
    target.addEventListener("dragover", (e) => e.preventDefault());
    target.addEventListener("drop", (e) => { e.preventDefault(); depth = 0; if (hint) { hint.remove(); hint = null; } box.addFiles([...e.dataTransfer.files]); });
  }

  // ------------------------------------------------------------ новый чат
  function viewNew(projectId) {
    S.current = null;
    if (projectId) S.draft.project = projectId;
    const project = S.projects.find((p) => p.id === S.draft.project);
    const uploads = S.draft.uploads;
    const hour = new Date().getHours();
    const hello = hour < 5 ? "Доброй ночи" : hour < 12 ? "Доброе утро" : hour < 18 ? "Добрый день" : "Добрый вечер";
    const box = composer({ uploads, placeholder: "Чем займёмся?", onSend: async (text, ids, atts) => {
      try {
        const chat = await api("/api/chats", { method: "POST", body: { agent_id: S.draft.agent, engine_id: S.draft.engine || "", project_id: S.draft.project } });
        S.pendingSend = { text, ids, atts };
        S.draft.project = null;
        go("#/chat/" + chat.id);
      } catch (e) { toast(e.message); }
    } });
    box.querySelector(".slot-a").append(agentSelect(S.draft.agent, (v) => (S.draft.agent = v)));
    box.querySelector(".slot-b").append(engineSelect(S.draft.engine, (v) => (S.draft.engine = v)));
    if (project) box.querySelector(".slot-c").append(h("span", { class: "project-tag" }, "▦ " + project.name));
    const starters = [
      ["Разбери задачу", "Помоги разложить мою задачу на шаги и сроки: "],
      ["Пост для LinkedIn", "Напиши пост для LinkedIn на азербайджанском про "],
      ["Отчёт по рекламе", "Сделай отчёт клиенту по таргету за прошлую неделю"],
      ["Сценарий рилса", "Придумай сценарий рилса на 30 секунд для моего магазина про "],
    ];
    const main = h("main", { class: "main" },
      topbar("", [], false),
      h("div", { class: "scroll" }, h("div", { class: "wrap welcome" },
        h("h2", {}, `${hello}, ${S.me.username[0].toUpperCase() + S.me.username.slice(1)}`),
        h("p", { class: "sub" }, project ? `Новый чат в проекте «${project.name}»` : "Выбери агента и модель внизу или просто пиши главному."),
        S.registryMissing ? h("div", { class: "notice warn" }, `Не нашёл набор агентов (registry.json) в папке ${S.myduetDir}. Проверь MYDUET_DIR в .env.`) : null,
        box,
        h("div", { class: "starter-grid" }, starters.map(([t, p]) => h("button", { class: "starter", onclick: () => { const ta = box.querySelector("textarea"); ta.value = p; S.draft.text = p; ta.dispatchEvent(new Event("input")); ta.focus(); } }, h("b", {}, t), p.slice(0, 60) + "…"))))));
    const sh = shell(main, "new");
    enableDrop(main, box);
    box.focus();
    return sh;
  }

  // ------------------------------------------------------------ чат
  async function viewChat(id) {
    let chat;
    try { chat = await api("/api/chats/" + id); } catch (e) { toast(e.message); return go("#/"); }
    S.current = chat;
    const project = S.projects.find((p) => p.id === chat.project_id);
    const list = h("div", { class: "messages" });
    const scroller = h("div", { class: "scroll" }, h("div", { class: "wrap" }, list));
    const uploads = [];
    let running = !!chat.running;
    let stickBottom = true;
    scroller.addEventListener("scroll", () => { stickBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80; });
    const toBottom = (force) => { if (force || stickBottom) scroller.scrollTop = scroller.scrollHeight; };

    const drawAll = () => {
      const lastM = chat.messages[chat.messages.length - 1];
      if (chat.run && lastM && lastM.role === "assistant" && lastM.status === "streaming" && !lastM.runInfo) lastM.runInfo = infoFromBeat(chat.run);
      list.replaceChildren(...chat.messages.map((m, i) => msgView(m, i === chat.messages.length - 1)));
      if (!chat.messages.length) list.append(h("div", { class: "status-note", style: "text-align:center" }, "Напиши первое сообщение"));
    };

    // Шаги инструментов: по умолчанию свёрнуты, разворачиваются по клику.
    // «running» и следующий «completed» одного инструмента показываем одной строкой.
    const toolsOpen = new Set();
    function toolsView(tools, msgId) {
      if (!tools || !tools.length) return null;
      const steps = [];
      for (const t of tools) {
        const last = steps[steps.length - 1];
        if (last && last.name === t.name && last.detail === "running" && t.detail && t.detail !== "running") last.detail = t.detail;
        else steps.push({ name: t.name, detail: t.detail });
      }
      const cur = steps[steps.length - 1];
      const open = toolsOpen.has(msgId);
      const el = h("details", { class: "tools", open },
        h("summary", {}, h("span", { class: "tools-arrow" }, "▸"), "🔧 Шагов: " + steps.length + " · " + cur.name + (cur.detail === "running" ? " …" : "")),
        h("ol", {}, steps.map((t) => h("li", {}, h("b", {}, t.name), t.detail ? " — " + t.detail : ""))));
      el.addEventListener("toggle", () => { if (el.open) toolsOpen.add(msgId); else toolsOpen.delete(msgId); });
      return el;
    }

    // «Ответить»: если в сообщении выделен кусок — цитируем его, иначе всё сообщение.
    function selectionIn(el) {
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed || !el) return "";
      return el.contains(sel.anchorNode) && el.contains(sel.focusNode) ? sel.toString().trim() : "";
    }
    function replyBtn(m, getEl) {
      let picked = "";
      return h("button", { title: "Ответить на это сообщение (можно сначала выделить кусок текста)",
        onmousedown: () => { picked = selectionIn(getEl()); },
        onclick: () => { const text = picked || selectionIn(getEl()) || m.content; picked = ""; setReply({ id: String(m.id), role: m.role, text }); } }, "Ответить");
    }

    function msgView(m, isLast) {
      if (m.role === "user") {
        const rt = m.reply_to && m.reply_to.text ? m.reply_to : null;
        const uel = h("div", { class: "msg user", "data-id": m.id },
          rt ? h("div", { class: "reply-quote", title: rt.id ? "Показать исходное сообщение" : "",
            onclick: () => { const src = rt.id && list.querySelector(`[data-id="${CSS.escape(rt.id)}"]`); if (src) { src.scrollIntoView({ behavior: "smooth", block: "center" }); src.classList.add("flash"); setTimeout(() => src.classList.remove("flash"), 1400); } } },
            "↪ " + snippet(rt.text)) : null,
          m.attachments && m.attachments.length ? h("div", { class: "atts" }, m.attachments.map((a) => h("a", { class: "att", href: "/api/uploads/" + a.id, target: "_blank" },
            a.is_image ? h("img", { src: "/api/uploads/" + a.id, alt: a.name }) : "📄", a.name))) : null,
          m.content ? h("div", { class: "bubble" }, m.content) : null,
          h("div", { class: "msg-actions" },
            m.content ? h("button", { title: "Скопировать текст сообщения", onclick: () => copyText(m.content) }, "Копировать") : null,
            m.content ? replyBtn(m, () => uel) : null));
        return uel;
      }
      const ag = agentById(m.agent_id), en = m.engine_id === "brief" ? { label: "утренняя сводка" } : engineById(m.engine_id);
      const body = m.content ? md(m.content) : (m.status === "streaming" ? h("div", { class: "thinking" }, h("i"), h("i"), h("i")) : h("div", { class: "status-note" }, m.status === "stopped" ? "Остановлено" : "Пустой ответ"));
      const el = h("div", { class: "msg assistant", "data-id": m.id },
        h("div", { class: "who-line" }, h("img", { class: "dot", src: "/static/icon.svg", alt: "" }), (ag ? ag.title : m.agent_id), h("span", { class: "status-note" }, en ? "· " + en.label : "")),
        toolsView(m.tools, m.id),
        m.status === "streaming" && m.runInfo ? runStatusEl(m.runInfo) : null,
        body,
        m.status === "stopped" ? h("div", { class: "status-note" }, "Ответ остановлен") : null,
        m.status !== "streaming" ? h("div", { class: "msg-actions" },
          m.content ? h("button", { title: "Скопировать текст ответа", onclick: () => copyText(m.content) }, "Копировать") : null,
          m.content ? replyBtn(m, () => el) : null,
          isLast && m.engine_id === "brief" ? h("button", { onclick: () => runBrief() }, "Собрать сводку заново")
            : isLast ? h("button", { onclick: () => sendMsg("", [], [], true) }, "Ответить заново") : null,
          S.me.role === "admin" && m.engine_id !== "brief" && !String(m.id).startsWith("live") ? h("button", { title: "Что делал этот ответ по шагам", onclick: () => showMsgLog(m.id) }, "Лог") : null) : null);
      return el;
    }

    async function sendMsg(text, ids, atts, retry = false) {
      if (running) return;
      const reply = retry ? null : replyTo;
      if (reply) replyTo = null;
      if (!retry) chat.messages.push({ id: "tmp" + Date.now(), role: "user", content: text, reply_to: reply, attachments: atts.map((a) => ({ id: a.id, name: a.name, is_image: a.is_image })) });
      else if (chat.messages.length && chat.messages[chat.messages.length - 1].role === "assistant") chat.messages.pop();
      const live = { id: "live", role: "assistant", content: "", tools: [], status: "streaming", agent_id: chat.agent_id, engine_id: chat.engine_id,
        runInfo: { t0: Date.now(), step: "отправляю запрос", stepT0: Date.now(), lastAt: Date.now() } };
      chat.messages.push(live);
      setRunning(true); drawAll(); toBottom(true);
      let liveEl = list.lastChild;
      const redraw = () => { const fresh = msgView(live, true); if (live.content) fresh.querySelector(".md")?.classList.add("cursor"); liveEl.replaceWith(fresh); liveEl = fresh; toBottom(); };
      let pending = false;
      const schedule = () => { if (!pending) { pending = true; requestAnimationFrame(() => { pending = false; redraw(); }); } };
      try {
        const r = await api(`/api/chats/${chat.id}/send`, { method: "POST", body: { content: text, upload_ids: ids, retry, reply_to: reply ? { id: String(reply.id).startsWith("tmp") || String(reply.id).startsWith("live") ? "" : reply.id, role: reply.role, text: reply.text } : null }, raw: true });
        if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || "Ошибка " + r.status); }
        const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let nl;
          while ((nl = buf.indexOf("\n")) >= 0) {
            const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
            if (!line.trim()) continue;
            const ev = JSON.parse(line);
            const ri = live.runInfo;
            if (ev.type === "heartbeat") { infoFromBeat(ev, ri); continue; } // строку статуса обновит таймер, перерисовка не нужна
            ri.lastAt = Date.now();
            if (ev.type === "start") ri.runId = ev.run_id;
            else if (ev.type === "delta") { live.content += ev.text; if (ri.step !== "пишет ответ") { ri.step = "пишет ответ"; ri.stepT0 = Date.now(); } }
            else if (ev.type === "tool") { live.tools.push(ev); if (!["completed", "done"].includes(ev.detail)) { ri.step = ev.name; ri.stepT0 = Date.now(); } }
            else if (ev.type === "error") live.error = ev.message;
            else if (ev.type === "end") live.status = ev.status;
            schedule();
          }
        }
      } catch (e) {
        live.status = "error"; live.content += (live.content ? "\n\n" : "") + "⚠️ " + e.message;
      }
      setRunning(false);
      await reload();
      loadChats().then(refreshSideList);
    }

    async function reload() {
      try { chat = await api("/api/chats/" + chat.id); S.current = chat; } catch (e) { /* ignore */ }
      titleEl.textContent = chat.title;
      drawAll(); toBottom();
    }

    let box;
    let replyTo = null;
    function setReply(q) {
      replyTo = q && q.text && q.text.trim() ? q : null;
      const fresh = buildComposer();
      box.replaceWith(fresh); box = fresh;
      box.focus();
    }
    function setRunning(v) {
      running = v;
      const fresh = buildComposer();
      box.replaceWith(fresh); box = fresh;
      if (!v) box.focus();
    }
    function buildComposer() {
      const b = composer({ uploads, running, quote: replyTo, onClearQuote: () => setReply(null), onStop: async () => { await api(`/api/chats/${chat.id}/stop`, { method: "POST" }).catch(() => {}); }, onSend: (t, ids, atts) => sendMsg(t, ids, atts) });
      b.querySelector(".slot-a").append(agentSelect(chat.agent_id, async (v) => { chat = Object.assign(chat, await api("/api/chats/" + chat.id, { method: "PATCH", body: { agent_id: v } })); toast("Агент: " + (agentById(v)?.title || v)); }));
      b.querySelector(".slot-b").append(engineSelect(chat.engine_id, async (v) => {
        try { Object.assign(chat, await api("/api/chats/" + chat.id, { method: "PATCH", body: { engine_id: v } })); toast("Модель: " + (engineById(v)?.label || v)); }
        catch (e) { toast(e.message); }
      }));
      if (project) b.querySelector(".slot-c").append(h("a", { class: "project-tag", href: "#/project/" + project.id, style: "text-decoration:none" }, "▦ " + project.name));
      return b;
    }
    box = buildComposer();

    const titleEl = h("span", {}, chat.title);
    const menu = h("button", { class: "icon-btn", title: "Действия", onclick: () => chatMenu(chat) }, "⋯");
    const main = h("main", { class: "main" },
      topbar("", [menu], true), scroller,
      h("div", { class: "composer-zone" }, h("div", { class: "wrap" }, box, h("div", { class: "hint" }, "ИИ может ошибаться. Проверяй важное."))));
    main.querySelector(".topbar h1").append(titleEl);
    shell(main, "chat");
    enableDrop(main, { addFiles: (fs) => box.addFiles(fs) });
    drawAll(); toBottom(true);

    if (S.pendingSend) { const p = S.pendingSend; S.pendingSend = null; sendMsg(p.text, p.ids, p.atts); }
    else if (running) {
      // ответ ещё пишется (например, вкладку обновили): подтягиваем сохранённый текст
      const poll = setInterval(async () => {
        if (S.current !== chat && S.current?.id !== chat.id) return clearInterval(poll);
        await reload();
        if (!chat.running) { clearInterval(poll); setRunning(false); }
      }, 2000);
    } else box.focus();
  }

  function refreshSideList() {
    const list = document.querySelector(".chat-list");
    if (!list) return;
    list.replaceChildren(...S.chats.map((c) => h("a", { class: "chat-item" + (S.current && S.current.id === c.id ? " active" : ""), href: "#/chat/" + c.id },
      c.pinned ? h("span", { class: "pin" }, "●") : null, h("span", { class: "t" }, c.title), c.project_name ? h("span", { class: "p" }, c.project_name) : null)));
  }

  async function chatMenu(chat) {
    const title = h("input", { value: chat.title });
    const proj = h("select", {}, h("option", { value: "" }, "— без проекта —"), S.projects.map((p) => h("option", { value: p.id, selected: p.id === chat.project_id }, p.name)));
    const pin = h("input", { type: "checkbox", checked: !!chat.pinned });
    const del = h("button", { class: "btn danger small", onclick: async () => {
      document.querySelector(".overlay")?.remove();
      if (await dialog({ title: "Удалить чат?", text: `«${chat.title}» удалится вместе с историей.`, ok: "Удалить", danger: true })) {
        await api("/api/chats/" + chat.id, { method: "DELETE" }); await loadChats(); go("#/");
      }
    } }, "Удалить чат");
    const ok = await dialog({ title: "Чат", ok: "Сохранить", body: h("div", {},
      h("div", { class: "field" }, h("label", {}, "Название"), title),
      h("div", { class: "field" }, h("label", {}, "Проект"), proj, h("small", {}, "В проекте ИИ видит инструкции и файлы проекта.")),
      h("label", { style: "display:flex;gap:8px;align-items:center;margin-bottom:14px" }, pin, "Закрепить вверху списка"),
      del) });
    if (!ok) return;
    await api("/api/chats/" + chat.id, { method: "PATCH", body: { title: title.value, project_id: proj.value, pinned: pin.checked } });
    await loadChats(); route();
  }

  // ------------------------------------------------------------ проекты
  async function viewProjects() {
    S.current = null;
    await refreshProjects();
    const create = async () => {
      const name = h("input", { placeholder: "Например: Реклама магазина" });
      const desc = h("input", { placeholder: "Коротко, о чём проект" });
      if (!(await dialog({ title: "Новый проект", ok: "Создать", body: h("div", {}, h("div", { class: "field" }, h("label", {}, "Название"), name), h("div", { class: "field" }, h("label", {}, "Описание"), desc)) }))) return;
      const p = await api("/api/projects", { method: "POST", body: { name: name.value, description: desc.value } });
      await refreshProjects(); go("#/project/" + p.id);
    };
    const main = h("main", { class: "main" }, topbar("Проекты", [h("button", { class: "btn primary small", onclick: create }, "+ Новый проект")]),
      h("div", { class: "scroll" }, h("div", { class: "wrap page" },
        h("h2", {}, "Проекты"),
        h("p", { class: "lead" }, "Проект собирает чаты, инструкции и файлы по одной теме. В чатах проекта ИИ читает его файлы."),
        S.projects.length ? h("div", { class: "grid" }, S.projects.map((p) => h("div", { class: "card click", onclick: () => go("#/project/" + p.id) },
          h("h3", {}, p.name), h("div", { class: "meta" }, p.description || "Без описания"),
          h("div", { class: "meta", style: "margin-top:8px" }, `${p.chats} чатов · ${p.files} файлов · ${fmtDate(p.updated_at)}`))))
          : h("div", { class: "notice" }, "Проектов пока нет. Создай первый, например «Курс по ИИ» или «Реклама магазина»."))));
    shell(main, "projects");
  }

  async function viewProject(id) {
    S.current = null;
    let p;
    try { p = await api("/api/projects/" + id); } catch (e) { toast(e.message); return go("#/projects"); }
    const name = h("input", { value: p.name });
    const desc = h("input", { value: p.description });
    const instr = h("textarea", { rows: 7, placeholder: "Например: отвечай на азербайджанском, бюджеты в манатах, клиент — кофейня…" }, p.instructions);
    instr.value = p.instructions;
    const save = async () => { await api("/api/projects/" + id, { method: "PATCH", body: { name: name.value, description: desc.value, instructions: instr.value } }); await refreshProjects(); toast("Сохранено"); };
    const fileIn = h("input", { type: "file", multiple: true, class: "hidden" });
    const upload = async (fs) => {
      if (!fs.length) return;
      const fd = new FormData(); for (const f of fs) fd.append("upload", f);
      toast("Загружаю…", 1200);
      try { await api(`/api/projects/${id}/files`, { method: "POST", body: fd }); viewProject(id); } catch (e) { toast(e.message); }
    };
    fileIn.addEventListener("change", () => upload([...fileIn.files]));
    const files = h("div", { class: "list" }, p.files.length ? p.files.map((f) => h("div", { class: "list-row" },
      h("span", {}, "📄"),
      h("div", { class: "grow" }, h("a", { href: `/api/projects/${id}/files/${f.id}`, target: "_blank" }, f.name), h("div", { class: "sub" }, fmtSize(f.size) + (f.text_chars ? ` · ${f.text_chars.toLocaleString("ru-RU")} символов текста` : " · текст не извлекается, ИИ увидит только путь"))),
      h("button", { class: "btn small danger", onclick: async () => { if (await dialog({ title: "Удалить файл?", text: f.name, ok: "Удалить", danger: true })) { await api(`/api/projects/${id}/files/${f.id}`, { method: "DELETE" }); viewProject(id); } } }, "Удалить")))
      : h("div", { class: "list-row" }, h("div", { class: "sub" }, "Файлов нет. Перетащи сюда документы, таблицы, PDF или тексты.")));
    const chats = h("div", { class: "list" }, p.chats.length ? p.chats.map((c) => h("a", { class: "list-row", href: "#/chat/" + c.id, style: "text-decoration:none;color:inherit" },
      h("div", { class: "grow" }, c.title, h("div", { class: "sub" }, (agentById(c.agent_id)?.title || c.agent_id) + " · " + fmtDate(c.updated_at)))))
      : h("div", { class: "list-row" }, h("div", { class: "sub" }, "Чатов в проекте пока нет.")));
    const main = h("main", { class: "main" }, topbar(p.name, [
      h("button", { class: "btn primary small", onclick: () => go("#/new/" + id) }, "+ Чат в проекте")]),
      h("div", { class: "scroll" }, h("div", { class: "wrap page" },
        h("h2", {}, p.name), h("p", { class: "lead" }, p.description || "Проект"),
        h("div", { class: "card", style: "margin-bottom:18px" },
          h("div", { class: "two" }, h("div", { class: "field" }, h("label", {}, "Название"), name), h("div", { class: "field" }, h("label", {}, "Описание"), desc)),
          h("div", { class: "field" }, h("label", {}, "Инструкции проекта"), instr, h("small", {}, "ИИ получает их в каждом чате этого проекта.")),
          h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: save }, "Сохранить"),
            h("button", { class: "btn danger", onclick: async () => { if (await dialog({ title: "Удалить проект?", text: "Удалятся его чаты и файлы.", ok: "Удалить", danger: true })) { await api("/api/projects/" + id, { method: "DELETE" }); await refreshProjects(); await loadChats(); go("#/projects"); } } }, "Удалить проект"))),
        h("div", { class: "btn-row", style: "justify-content:space-between;margin:8px 0" }, h("h3", { style: "margin:0" }, "Файлы проекта"), h("button", { class: "btn small", onclick: () => fileIn.click() }, "+ Добавить файлы"), fileIn),
        files,
        h("p", { class: "status-note" }, "Папка на диске: " + p.folder),
        h("h3", { style: "margin:22px 0 8px" }, "Чаты проекта"), chats)));
    shell(main, "projects");
    enableDrop(main, { addFiles: upload });
  }

  // ------------------------------------------------------------ настройки пользователя
  function viewSettings() {
    S.current = null;
    const old = h("input", { type: "password", autocomplete: "current-password" });
    const nw = h("input", { type: "password", autocomplete: "new-password" });
    const main = h("main", { class: "main" }, topbar("Настройки"), h("div", { class: "scroll" }, h("div", { class: "wrap page" },
      h("h2", {}, "Настройки"), h("p", { class: "lead" }, "Вход: " + S.me.username),
      h("div", { class: "card", style: "max-width:420px" },
        h("h3", {}, "Сменить пароль"),
        h("div", { class: "field" }, h("label", {}, "Старый пароль"), old),
        h("div", { class: "field" }, h("label", {}, "Новый пароль"), nw),
        h("button", { class: "btn primary", onclick: async () => { try { await api("/api/me/password", { method: "POST", body: { old: old.value, new: nw.value } }); toast("Пароль сменён"); old.value = nw.value = ""; } catch (e) { toast(e.message); } } }, "Сменить")),
      h("div", { style: "margin-top:18px" }, h("button", { class: "btn", onclick: async () => { await api("/api/logout", { method: "POST" }); S.me = null; renderLogin(); } }, "Выйти")))));
    shell(main, "settings");
  }


  // ------------------------------------------------------------ утренняя сводка
  const onHome = () => !location.hash || location.hash === "#" || location.hash === "#/";

  async function openTodayBrief(id) {
    await api("/api/brief/seen", { method: "POST" }).catch(() => {});
    if (S.brief) S.brief.seen = true;
    go("#/chat/" + id);
  }

  // При запуске: если сводка за сегодня готова и не открыта — открыть; если собирается — подождать.
  async function checkBrief(tries = 0, opened = false) {
    let st;
    try { st = await api("/api/brief"); } catch (e) { return; }
    S.brief = st;
    if (!st.enabled || !st.mine) return;
    if (st.today_chat_id && !st.seen && !st.running) {
      if (onHome() || opened || location.hash === "#/brief") return openTodayBrief(st.today_chat_id);
      if (!tries) toast("Утренняя сводка готова: раздел «Сводка» слева", 4000);
      return;
    }
    const waiting = st.running || (!st.today_chat_id && !st.error && new Date().getHours() >= st.after_hour);
    if (waiting && tries < 75) {
      if (!tries && onHome()) toast("Собираю утреннюю сводку…", 3000);
      setTimeout(() => checkBrief(tries + 1, opened), 4000);
    } else if (st.error && opened) toast("Сводка не собралась: " + st.error, 6000);
  }

  async function runBrief() {
    try { await api("/api/brief/run", { method: "POST" }); } catch (e) { return toast(e.message); }
    toast("Собираю сводку: почта, календарь, реклама, задачи…", 3500);
    if (location.hash === "#/brief") viewBrief();
    const wait = async (n) => {
      let st; try { st = await api("/api/brief"); } catch (e) { return; }
      S.brief = st;
      if (st.running && n < 90) return setTimeout(() => wait(n + 1), 3000);
      if (st.today_chat_id && !st.error) return openTodayBrief(st.today_chat_id);
      toast("Сводка не собралась: " + (st.error || "неизвестная ошибка"), 6000);
      if (location.hash === "#/brief") viewBrief();
    };
    setTimeout(() => wait(0), 2500);
  }

  const SETUP = {
    mail: ["Почта Gmail", [
      "Включи двухэтапную проверку в аккаунте Google, если её ещё нет (Аккаунт Google → Безопасность).",
      "Открой страницу myaccount.google.com/apppasswords и создай пароль приложения с названием My Duet. Google покажет 16 букв.",
      "В файле .env приложения впиши две строки: GMAIL_ADDRESS=твой адрес и GMAIL_APP_PASSWORD=эти 16 букв.",
      "Закрой и снова открой My Duet. Почта открывается только для чтения: письма не помечаются прочитанными, ничего не отправляется.",
    ], "Пароль приложения даёт доступ ко всей почте. Он хранится только в .env на этом компьютере и в GitHub не попадает. Удалить его можно на той же странице Google."],
    calendar: ["Google Календарь", [
      "Открой calendar.google.com → шестерёнка → Настройки → слева нажми на свой календарь.",
      "В разделе «Интеграция календаря» скопируй «Секретный адрес в формате iCal».",
      "Впиши в .env: GOOGLE_CALENDAR_ICS=этот адрес (несколько календарей — через запятую) и перезапусти My Duet.",
    ], "Секретный адрес даёт только чтение календаря. Никому его не показывай; если утёк, в тех же настройках есть «Сбросить»."],
    meta: ["Рекламные кабинеты Meta (по желанию)", [
      "Без этого сводка всё равно видит письма Meta об отклонённой оплате и блокировках. Прямое подключение добавляет статус каждого кабинета и вчерашний расход.",
      "business.facebook.com → Настройки компании → Пользователи → Системные пользователи → Добавить (роль «Сотрудник»).",
      "У этого пользователя «Назначить ресурсы» → Рекламные аккаунты → отметь нужные, право на просмотр.",
      "«Создать токен» → выбери своё приложение Meta (если нет — создай в developers.facebook.com, тип «Бизнес») → разрешение ads_read → срок «Никогда».",
      "Впиши в .env: META_ACCESS_TOKEN=токен (по желанию META_AD_ACCOUNT_IDS=номера через запятую) и перезапусти My Duet.",
    ], "Токен только читает рекламу. Хранится в .env на этом компьютере."],
  };

  async function viewBrief() {
    S.current = null;
    const content = h("div", {}, h("div", { class: "status-note" }, "Загружаю…"));
    const main = h("main", { class: "main" }, topbar("Утренняя сводка", [h("button", { class: "btn primary small", onclick: runBrief }, "Сводка сейчас")]),
      h("div", { class: "scroll" }, h("div", { class: "wrap page" }, content)));
    shell(main, "brief");
    let st;
    try { st = await api("/api/brief"); } catch (e) { content.replaceChildren(h("div", { class: "notice bad" }, e.message)); return; }
    S.brief = st;
    const src = st.sources || {};
    const badge = (key) => {
      const cfg = key === "memory" ? true : st.configured[key];
      const s = src[key];
      if (!cfg) return h("span", { class: "badge" }, "не подключено");
      if (!s) return h("span", { class: "badge" }, "ещё не проверялось");
      return s.ok ? h("span", { class: "badge ok" }, "работает") : h("span", { class: "badge bad" }, "ошибка");
    };
    const row = (key, title, sub) => h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, title),
      h("div", { class: "sub" }, (src[key] && src[key].error) || sub)), badge(key));
    const hl = src.health || {};
    const healthRows = src.health ? [
      h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, "Hermes")), h("span", { class: "badge " + (hl.hermes && hl.hermes.ok ? "ok" : "bad") }, hl.hermes && hl.hermes.ok ? "работает" : "не отвечает")),
      hl.claude_code && hl.claude_code.enabled ? h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, "Вход в Claude Code"),
        h("div", { class: "sub" }, hl.claude_code.error || (hl.claude_code.expires_in_days != null ? `истекает через ${hl.claude_code.expires_in_days} дн.` : ""))),
        h("span", { class: "badge " + (hl.claude_code.logged_in ? "ok" : "bad") }, hl.claude_code.logged_in ? "есть" : "нет")) : null,
      hl.openrouter_free ? h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, "Бесплатные запросы OpenRouter")),
        h("span", { class: "badge" }, `осталось ${hl.openrouter_free.remaining} из ${hl.openrouter_free.limit}`)) : null,
    ] : [];
    const check = h("button", { class: "btn small", onclick: async () => {
      check.disabled = true; check.textContent = "Проверяю…";
      try { await api("/api/brief/check", { method: "POST" }); } catch (e) { toast(e.message); }
      viewBrief();
    } }, "Проверить подключения");
    const setup = Object.entries(SETUP).filter(([k]) => !st.configured[k] || (src[k] && !src[k].ok)).map(([k, [title, steps, note]]) =>
      h("details", { class: "card", style: "margin-bottom:10px" }, h("summary", { style: "cursor:pointer;font-weight:600" }, "Как подключить: " + title),
        h("ol", {}, steps.map((t) => h("li", { style: "margin:4px 0" }, t))), h("div", { class: "meta" }, note)));
    content.replaceChildren(
      h("h2", {}, "Утренняя сводка"),
      h("p", { class: "lead" }, `Собирается сама при первом запуске My Duet за день (не раньше ${st.after_hour}:00): почта, календарь, реклама Meta, задачи из памяти и здоровье приложения. На одну сводку уходит один запрос к модели.`),
      st.running ? h("div", { class: "notice" }, "Собираю сводку: " + (st.step || "…")) : null,
      st.error ? h("div", { class: "notice bad" }, "Последняя сводка не собралась: " + st.error) : null,
      st.write_error ? h("div", { class: "notice warn" }, "Модель не ответила, сегодняшняя сводка собрана по шаблону. Причина: " + st.write_error) : null,
      h("div", { class: "btn-row", style: "margin-bottom:14px" },
        st.today_chat_id ? h("button", { class: "btn primary", onclick: () => openTodayBrief(st.today_chat_id) }, "Открыть сегодняшнюю") : null, check),
      h("h3", {}, "Источники"),
      h("div", { class: "list", style: "margin-bottom:14px" },
        row("mail", "Почта Gmail", "Письма за ночь без рекламы и соцсетей, только чтение"),
        row("calendar", "Google Календарь", "Встречи сегодня и завтра до 12:00"),
        row("meta", "Рекламные кабинеты Meta", "Статус оплаты и блокировки, вчерашний расход"),
        row("memory", "Задачи и долги из памяти", "memory/tasks.md и open-loops.md"),
        ...healthRows),
      setup.length ? h("div", {}, ...setup, h("p", { class: "status-note" }, "Файл настроек: " + st.env_file + ". Модель для сводки: BRIEF_ENGINE (auto, openrouter, claude-code, template).")) : null,
      h("h3", { style: "margin-top:18px" }, "Прошлые сводки"),
      h("div", { class: "list" }, st.history.length ? st.history.map((c) => h("a", { class: "list-row", href: "#/chat/" + c.id, style: "text-decoration:none;color:inherit" },
        h("div", { class: "grow" }, c.title, h("div", { class: "sub" }, fmtDate(c.updated_at)))))
        : h("div", { class: "list-row" }, h("div", { class: "sub" }, "Сводок пока не было."))));
  }

  async function viewTasks(focus) {
    S.current = null;
    const content = h("div", {}, h("div", { class: "status-note" }, "Загружаю…"));
    const main = h("main", { class: "main" }, topbar("Задачи"), h("div", { class: "scroll" }, h("div", { class: "wrap page" }, content)));
    shell(main, "brief");
    let t;
    try { t = await api("/api/brief/tasks"); } catch (e) { content.replaceChildren(h("div", { class: "notice bad" }, e.message)); return; }
    const tone = (st) => /нужен/i.test(st) ? "warn" : /заблок/i.test(st) ? "bad" : /готово/i.test(st) ? "ok" : "";
    const cards = t.tasks.map((x) => h("div", { class: "card", id: "task-" + x.id, style: "margin-bottom:10px" + (x.id === focus ? ";border-color:var(--accent)" : "") },
      h("div", { style: "display:flex;gap:8px;align-items:center;justify-content:space-between" }, h("h3", {}, x.id + " " + x.title), x.status ? h("span", { class: "badge " + tone(x.status) }, x.status) : null),
      x.question ? h("div", { class: "meta" }, "Вопрос: " + x.question) : null,
      x.next ? h("div", { class: "meta" }, "Следующий шаг: " + x.next) : null,
      x.due ? h("div", { class: "meta" }, "Срок: " + x.due) : null,
      x.whose ? h("div", { class: "meta" }, "Чья: " + x.whose) : null));
    content.replaceChildren(
      h("h2", {}, "Задачи"),
      h("p", { class: "lead" }, "Доска задач из памяти агентов. Менять её можно словами в чате: «добавь задачу…», «T-012 готово»."),
      !t.found ? h("div", { class: "notice warn" }, "Не нашёл файл " + t.file) : null,
      ...(cards.length ? cards : [t.text.trim() ? md(t.text) : h("div", { class: "notice" }, "Задач пока нет.")]),
      h("p", { class: "status-note" }, "Файл: " + t.file));
    if (focus) document.getElementById("task-" + focus)?.scrollIntoView({ block: "center" });
  }

  // ------------------------------------------------------------ расход
  const fmtTok = (n) => { n = +n || 0; return n >= 1e6 ? (n / 1e6).toFixed(2).replace(".", ",") + " млн" : n >= 1e4 ? Math.round(n / 1e3) + " тыс." : n.toLocaleString("ru-RU"); };
  const fmtUsd = (n) => { n = +n || 0; if (n === 0) return "$0"; if (n < 0.0001) return "<$0,0001"; return "$" + n.toFixed(n < 0.1 ? 4 : 2).replace(".", ","); };
  const fmtTime = (sec) => new Date(sec * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  const fmtWhen = (sec) => { const d = new Date(sec * 1000); return d.toDateString() === new Date().toDateString() ? "сегодня в " + fmtTime(sec) : d.toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); };
  const KIND = { paid: ["платная", "warn"], free: ["бесплатная", "ok"], subscription: ["подписка", "ok"], unknown: ["не знаю", ""] };

  function meter(used, limit) {
    const pct = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
    return h("div", { class: "meter" + (pct >= 90 ? " bad" : pct >= 70 ? " warn" : "") }, h("span", { style: `width:${pct}%` }));
  }

  async function viewUsage(period, refresh = false) {
    S.current = null;
    S.usageAll = S.usageAll ?? (S.me.role === "admin");
    const periods = [["today", "Сегодня"], ["7d", "7 дней"], ["30d", "30 дней"], ["all", "Всё время"]];
    const content = h("div", {}, h("div", { class: "status-note" }, "Считаю…"));
    const allBox = S.me.role === "admin" ? h("label", { class: "usage-all" }, h("input", { type: "checkbox", checked: S.usageAll, onchange: (e) => { S.usageAll = e.target.checked; viewUsage(period); } }), "все пользователи") : null;
    const main = h("main", { class: "main" }, topbar("Расход", [h("button", { class: "btn small", onclick: () => viewUsage(period, true) }, "Обновить")]),
      h("div", { class: "scroll" }, h("div", { class: "wrap page", style: "max-width:1000px" },
        h("h2", {}, "Расход"),
        h("p", { class: "lead" }, "Сколько запросов, токенов и денег ушло на каждую модель. Сутки считаются по UTC, как у OpenRouter."),
        h("div", { class: "tabs" }, periods.map(([k, t]) => h("button", { class: "tab" + (k === period ? " active" : ""), onclick: () => go("#/usage/" + k) }, t)), allBox),
        content)));
    shell(main, "usage");
    let u, or;
    try {
      [u, or] = await Promise.all([
        api(`/api/usage?period=${period}&everyone=${S.usageAll ? "true" : "false"}`),
        api("/api/usage/openrouter" + (refresh ? "?refresh=true" : "")).catch((e) => ({ ok: false, error: e.message })),
      ]);
    } catch (e) { content.replaceChildren(h("div", { class: "notice bad" }, e.message)); return; }
    const reset = fmtTime(u.reset_at);
    const cards = [];

    // --- бесплатные модели OpenRouter
    const fd = or && or.free_daily;
    const freeCard = h("div", { class: "card usage-card" }, h("h3", {}, "Бесплатные модели OpenRouter, сегодня"));
    if (fd && fd.limit) {
      freeCard.append(
        h("div", { class: "big-nums" },
          h("div", {}, h("b", {}, fd.remaining ?? Math.max(0, fd.limit - (fd.used || 0))), h("small", {}, "осталось")),
          h("div", {}, h("b", {}, fd.used ?? 0), h("small", {}, "использовано")),
          h("div", {}, h("b", {}, fd.limit), h("small", {}, "лимит в день"))),
        meter(fd.used || 0, fd.limit),
        h("div", { class: "meta" }, `Обнулится в ${reset} (00:00 UTC). Лимит общий на все бесплатные модели аккаунта, считает сам OpenRouter, включая запросы, которые Hermes делает сам.`));
    } else {
      freeCard.append(
        h("div", { class: "big-nums" }, h("div", {}, h("b", {}, u.or_free_app_today), h("small", {}, "запросов из приложения"))),
        h("div", { class: "meta" }, or && or.has_key
          ? (or.error ? "Остаток не получил: " + or.error : "OpenRouter не прислал счётчик бесплатных запросов.")
          : "Точный остаток покажет сам OpenRouter: впиши OPENROUTER_API_KEY в .env приложения или в .env Hermes. Лимит 50 в день, а если ты купил 10+ кредитов, 1000."),
        h("div", { class: "meta" }, `Обнулится в ${reset} (00:00 UTC).`));
    }
    freeCard.append(h("div", { class: "meta" }, `За последнюю минуту из приложения: ${u.or_free_app_minute} из ${u.or_free_per_minute}. Токены у бесплатных моделей OpenRouter по дням не ограничены, лимит только на число запросов.`));
    if (u.or_last_429 && u.now - u.or_last_429.seen_at < 86400) {
      const r = u.or_last_429;
      freeCard.append(h("div", { class: "meta" }, `Последний отказ «слишком много запросов» был ${fmtWhen(r.seen_at)}` + (r.reset ? `, OpenRouter обещал снять его в ${fmtTime(+r.reset / 1000)}` : "") + "."));
    }
    cards.push(freeCard);

    // --- деньги на OpenRouter (только админ)
    if (u.is_admin) {
      const money = h("div", { class: "card usage-card" }, h("h3", {}, "Деньги на OpenRouter"));
      if (or && or.ok) {
        money.append(h("div", { class: "big-nums" },
          h("div", {}, h("b", {}, fmtUsd(or.usage_daily)), h("small", {}, "сегодня")),
          h("div", {}, h("b", {}, fmtUsd(or.usage_weekly)), h("small", {}, "за неделю")),
          h("div", {}, h("b", {}, fmtUsd(or.usage_monthly)), h("small", {}, "за месяц")),
          h("div", {}, h("b", {}, fmtUsd(or.usage)), h("small", {}, "всего"))));
        if (or.credits) money.append(h("div", { class: "meta" }, h("b", {}, "Баланс: " + fmtUsd(or.credits.balance)), ` (куплено ${fmtUsd(or.credits.total)}, потрачено ${fmtUsd(or.credits.used)})`));
        else if (or.limit != null) money.append(h("div", { class: "meta" }, `У ключа лимит ${fmtUsd(or.limit)}${or.limit_reset ? " (" + or.limit_reset + ")" : ""}, осталось ${fmtUsd(or.limit_remaining)}.`));
        else money.append(h("div", { class: "meta" }, or.credits_error || "Остаток баланса OpenRouter отдаёт только по ключу управления (management key). Впиши его в OPENROUTER_MANAGEMENT_KEY, если хочешь видеть баланс здесь."));
        money.append(h("div", { class: "meta" }, "Это расход всего ключа: сюда входят и запросы Hermes, и запросы из других программ с этим ключом. Ключ взят из: " + or.key_from + "."));
      } else {
        money.append(h("div", { class: "meta" }, or && or.has_key ? (or.error || "OpenRouter не ответил.") : "Ключ OpenRouter не найден. Впиши OPENROUTER_API_KEY в .env приложения, или приложение возьмёт его из .env Hermes."));
      }
      cards.push(money);
    }

    // --- подписка Claude
    const hasSub = u.models.some((m) => m.kind === "subscription");
    if (u.claude_code_enabled || hasSub) {
      const sub = h("div", { class: "card usage-card" }, h("h3", {}, "Claude по подписке"));
      const TYPE = { five_hour: "окно 5 часов", seven_day: "неделя", seven_day_opus: "неделя, Opus", seven_day_sonnet: "неделя, Sonnet", overage: "сверх лимита" };
      const STAT = { allowed: ["в норме", "ok"], allowed_warning: ["близко к лимиту", "warn"], rejected: ["исчерпан", "bad"] };
      if (u.claude_limits.length) {
        sub.append(h("div", { class: "list", style: "margin:6px 0" }, u.claude_limits.map((l) => {
          const st = STAT[l.status] || [l.status || "?", ""];
          return h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, TYPE[l.type] || l.type),
            h("div", { class: "sub" }, (typeof l.utilization === "number" ? `использовано ${Math.round(l.utilization * 100)}%` : "процент Claude Code не прислал")
              + (l.resetsAt ? ` · обновится ${fmtWhen(+l.resetsAt > 1e12 ? +l.resetsAt / 1000 : +l.resetsAt)}` : "") + ` · данные ${fmtWhen(l.seen_at)}`)),
            h("span", { class: "badge " + st[1] }, st[0]));
        })));
      }
      sub.append(h("div", { class: "meta" }, "Остаток подписки приложение не видит: Claude Code сообщает только состояние лимита, а точный процент присылает обычно когда ты близко к пределу. Полная картина в самом Claude Code по команде /usage. Деньги по подписке не списываются, а «по ценам API» ниже это только для сравнения."));
      cards.push(sub);
    }

    // --- таблица по моделям
    const rows = u.models.map((m) => {
      const k = KIND[m.kind] || KIND.unknown;
      let money, left;
      if (m.kind === "paid") {
        money = [m.cost_usd ? fmtUsd(m.cost_usd) : null, m.cost_est_usd ? "≈" + fmtUsd(m.cost_est_usd) : null].filter(Boolean).join(" + ") || (m.cost_unknown ? "нет данных" : "$0");
        left = "по балансу, см. выше";
      } else if (m.kind === "subscription") {
        money = h("span", {}, "$0", m.api_equiv_usd ? h("small", {}, "по ценам API ≈" + fmtUsd(m.api_equiv_usd)) : null);
        left = "лимит подписки";
      } else if (m.kind === "free") {
        money = "$0";
        left = m.or_free ? (fd && fd.limit ? `${fd.remaining ?? "?"} из ${fd.limit} (общий лимит)` : "общий лимит, см. выше") : "лимит не известен";
      } else { money = "нет цены"; left = "—"; }
      const tokens = +m.tokens_known ? h("span", {}, fmtTok(m.input_tokens) + " / " + fmtTok(m.output_tokens),
        +m.cache_read ? h("small", {}, "из кэша " + fmtTok(m.cache_read)) : null,
        +m.tokens_unknown ? h("small", {}, `без данных о токенах: ${m.tokens_unknown}`) : null) : h("span", { class: "status-note" }, "движок не прислал");
      return h("tr", {},
        h("td", {}, h("b", {}, m.label), h("small", {}, m.model || m.engine_id || ""), h("span", { class: "badge " + k[1] }, k[0])),
        h("td", { class: "num" }, String(m.requests), +m.errors ? h("small", { class: "bad" }, `ошибок ${m.errors}`) : null,
          period !== "today" ? h("small", {}, `сегодня ${m.today_requests}`) : null),
        h("td", { class: "num" }, tokens),
        h("td", { class: "num" }, money),
        h("td", {}, left));
    });
    const table = u.models.length
      ? h("div", { class: "table-wrap" }, h("table", { class: "usage-table" },
          h("thead", {}, h("tr", {}, h("th", {}, "Модель"), h("th", { class: "num" }, "Ответов"), h("th", { class: "num" }, "Токены вход / выход"), h("th", { class: "num" }, "Деньги"), h("th", {}, "Осталось"))),
          h("tbody", {}, rows)))
      : h("div", { class: "notice" }, "За этот период ответов ещё не было. Счёт ведётся с этой версии приложения, старые чаты не учтены.");
    const notes = h("div", { class: "meta", style: "margin-top:10px" },
      "Один ответ = одно сообщение в чате. Hermes на один ответ может сделать несколько запросов к модели (инструменты, подагенты), поэтому счётчик OpenRouter бывает больше. Деньги со знаком ≈ посчитаны по ценам из списка моделей, когда движок не прислал точную цену."
      + (u.hermes_default.model ? ` Основная модель Hermes сейчас: ${u.hermes_default.model}.` : ""));
    content.replaceChildren(h("div", { class: "usage-cards" }, cards), h("h3", { style: "margin:22px 0 8px" }, "По моделям"), table, notes);
  }

  // ------------------------------------------------------------ админка
  async function viewAdmin(tab) {
    S.current = null;
    const tabs = [["tree", "Схема"], ["agents", "Агенты"], ["skills", "Навыки"], ["models", "Модели"], ["status", "Состояние"], ["logs", "Логи"], ["users", "Пользователи"]];
    const content = h("div", {}, h("div", { class: "status-note" }, "Загружаю…"));
    const main = h("main", { class: "main" }, topbar("Админка"), h("div", { class: "scroll" }, h("div", { class: "wrap page", style: "max-width:1000px" },
      h("h2", {}, "Агенты и админка"),
      h("p", { class: "lead" }, "Здесь ты добавляешь и улучшаешь агентов. Всё пишется в тот же набор файлов: " + S.myduetDir),
      h("div", { class: "tabs" }, tabs.map(([k, t]) => h("button", { class: "tab" + (k === tab ? " active" : ""), onclick: () => go("#/admin/" + k) }, t))),
      content)));
    shell(main, "admin");
    try {
      await reloadBootstrap();
      const fn = { tree: adminTree, agents: adminAgents, skills: adminSkills, models: adminModels, status: adminStatus, logs: adminLogs, users: adminUsers }[tab] || adminTree;
      content.replaceChildren(await fn());
    } catch (e) { content.replaceChildren(h("div", { class: "notice bad" }, e.message)); }
  }

  async function reloadBootstrap() {
    const b = await api("/api/bootstrap");
    Object.assign(S, { agents: b.agents, engines: b.engines, departments: b.departments, defaultEngine: b.default_engine, registryMissing: b.registry_missing });
  }

  function node(a, root = false) {
    return h("div", { class: "node" + (root ? " root" : ""), onclick: () => go("#/admin/agent/" + a.id), title: a.description },
      h("div", { class: "n" }, a.number + " · " + a.id), h("div", { class: "t" }, a.title),
      h("div", { class: "s" }, (a.skills || []).length + " навыков" + (a.engine ? " · модель: " + a.engine : "")));
  }

  function adminTree() {
    const root = S.agents.find((a) => a.id === "main-assistant");
    const others = S.agents.filter((a) => a.id !== "main-assistant");
    const byDept = {};
    for (const a of others) (byDept[a.department] = byDept[a.department] || []).push(a);
    const deptBoxes = Object.entries(byDept).map(([dept, items]) => {
      // внутри отдела: сначала те, кто подчиняется главному или людям вне отдела, под ними — их подчинённые
      const ids = new Set(items.map((a) => a.id));
      const tops = items.filter((a) => !a.lead || a.lead === "main-assistant" || !ids.has(a.lead));
      const kidsOf = (id) => items.filter((a) => a.lead === id);
      const branch = (a) => h("div", {}, node(a), kidsOf(a.id).length ? h("div", { class: "sub-kids", style: "margin-top:6px" }, kidsOf(a.id).map(branch)) : null);
      return h("div", { class: "dept" }, h("h4", {}, h("span", {}, S.departments[dept] || dept), h("span", {}, items.length)),
        h("div", { class: "kids" }, tops.map(branch)));
    });
    // подчинённые из других отделов (например, контент под маркетинг-директором) показываем с пометкой
    return h("div", { class: "tree" },
      h("div", { class: "btn-row", style: "justify-content:space-between" },
        h("div", { class: "status-note" }, `${S.agents.length} агентов в ${Object.keys(byDept).length + (root ? 1 : 0)} отделах. Нажми на агента, чтобы открыть и изменить.`),
        h("button", { class: "btn primary small", onclick: () => go("#/admin/agent/new") }, "+ Новый агент")),
      root ? h("div", { class: "tree-root" }, node(root, true)) : h("div", { class: "notice warn" }, "Нет главного агента main-assistant"),
      h("div", { class: "depts" }, deptBoxes),
      h("p", { class: "status-note" }, "Руководитель показан над подчинёнными внутри отдела. Если руководитель в другом отделе (например, маркетинг-директор над контентом), это видно в карточке агента в поле «Руководитель»."));
  }

  function adminAgents() {
    return h("div", {},
      h("div", { class: "btn-row", style: "justify-content:flex-end;margin-bottom:10px" }, h("button", { class: "btn primary small", onclick: () => go("#/admin/agent/new") }, "+ Новый агент")),
      h("div", { class: "list" }, S.agents.map((a) => h("div", { class: "list-row", style: "cursor:pointer", onclick: () => go("#/admin/agent/" + a.id) },
        h("span", { class: "badge" }, a.number),
        h("div", { class: "grow" }, h("b", {}, a.title), " ", h("span", { class: "status-note" }, a.id), h("div", { class: "sub" }, a.description)),
        h("span", { class: "badge" }, S.departments[a.department] || a.department)))));
  }

  async function adminSkills() {
    const skills = await api("/api/admin/skills");
    return h("div", {},
      h("div", { class: "btn-row", style: "justify-content:flex-end;margin-bottom:10px" }, h("button", { class: "btn primary small", onclick: () => go("#/admin/skill/new") }, "+ Новый навык")),
      h("div", { class: "list" }, skills.map((s) => h("div", { class: "list-row", style: "cursor:pointer", onclick: () => go("#/admin/skill/" + s.id) },
        h("div", { class: "grow" }, h("b", {}, s.id), h("div", { class: "sub" }, s.description)),
        h("span", { class: "badge" + (s.used_by.length ? "" : " warn") }, s.used_by.length ? s.used_by.length + " аг." : "ни у кого")))));
  }

  function adminModels() {
    const list = S.engines.filter((e) => e.provider !== "hermes");
    const form = { id: h("input", { placeholder: "my-model" }), label: h("input", { placeholder: "Как показывать в списке" }),
      provider: h("select", {}, ["openrouter", "nvidia", "ollama"].map((p) => h("option", { value: p }, p))),
      model: h("input", { placeholder: "например qwen/qwen3-coder:free" }), price_in: h("input", { type: "number", step: "0.01", value: "0" }),
      price_out: h("input", { type: "number", step: "0.01", value: "0" }), free: h("input", { type: "checkbox" }), note: h("input", {}) };
    return h("div", {},
      h("div", { class: "notice" }, "Модель по умолчанию для новых чатов — строка active в config/engine.yaml. В каждом чате модель можно сменить внизу. Чтобы модель по запросу работала в Hermes, в его config.yaml нужен provider; см. README."),
      h("div", { class: "list" }, list.map((e) => h("div", { class: "list-row" },
        h("div", { class: "grow" }, h("b", {}, e.label), " ", h("span", { class: "status-note" }, e.id), h("div", { class: "sub" }, `${e.provider} · ${e.model || "—"} · ${e.free ? "бесплатно" : "$" + e.price_in + "/$" + e.price_out + " за 1 млн"}${e.note ? " · " + e.note : ""}`)),
        e.available === false ? h("span", { class: "badge warn", title: e.why_off }, "выкл.") : null,
        e.id === S.defaultEngine ? h("span", { class: "badge ok" }, "по умолчанию")
          : h("button", { class: "btn small", disabled: e.available === false, onclick: async () => { try { await api("/api/admin/engines/active", { method: "POST", body: { id: e.id } }); toast("По умолчанию: " + e.label); viewAdmin("models"); } catch (ex) { toast(ex.message, 5000); } } }, "Сделать основной")))),
      h("div", { class: "card", style: "margin-top:18px" }, h("h3", {}, "Добавить модель"),
        h("div", { class: "two" }, h("div", { class: "field" }, h("label", {}, "id (латиницей)"), form.id), h("div", { class: "field" }, h("label", {}, "Название"), form.label)),
        h("div", { class: "two" }, h("div", { class: "field" }, h("label", {}, "Провайдер"), form.provider), h("div", { class: "field" }, h("label", {}, "id модели у провайдера"), form.model)),
        h("div", { class: "two" }, h("div", { class: "field" }, h("label", {}, "Цена вход, $ за 1 млн"), form.price_in), h("div", { class: "field" }, h("label", {}, "Цена выход, $ за 1 млн"), form.price_out)),
        h("label", { style: "display:flex;gap:8px;align-items:center;margin-bottom:12px" }, form.free, "Бесплатная"),
        h("div", { class: "field" }, h("label", {}, "Заметка"), form.note),
        h("button", { class: "btn primary", onclick: async () => {
          try { await api("/api/admin/engines", { method: "POST", body: { id: form.id.value, label: form.label.value, provider: form.provider.value, model: form.model.value, price_in: +form.price_in.value, price_out: +form.price_out.value, free: form.free.checked, note: form.note.value } }); toast("Модель добавлена"); viewAdmin("models"); }
          catch (e) { toast(e.message, 6000); }
        } }, "Добавить")));
  }

  async function adminStatus() {
    let s;
    try { s = await api("/api/admin/status"); }
    catch (e) { return h("div", { class: "notice warn" }, "Не удалось проверить состояние: " + e.message + " Открой вкладку «Логи», там подробности."); }
    s.hermes = s.hermes || {}; s.claude_code = s.claude_code || {}; s.registry = s.registry || {};
    const log = h("pre", { class: "log" }, s.registry.log || s.registry.error || "Пусто");
    const row = (title, ok, text) => h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, title), h("div", { class: "sub" }, text)), h("span", { class: "badge " + (ok ? "ok" : "bad") }, ok ? "работает" : "нет"));
    const cc = s.claude_code;
    return h("div", {},
      h("div", { class: "list" },
        row("Hermes", s.hermes.ok, `${s.hermes.url} · режим ${s.hermes.mode}` + (s.hermes.error ? " · " + s.hermes.error : "") + (s.hermes.key_problem ? " · ключ не подходит" : "")),
        row("Claude Code (подписка)", cc.enabled && cc.found, !cc.enabled ? "Выключен (CLAUDE_CODE_ENABLED=false)" : cc.found ? `${cc.path} · ${cc.version || ""}` + (cc.error ? " · " + cc.error : "") : "Программа claude не найдена" + (cc.error ? " · " + cc.error : "")),
        row("Набор агентов", s.registry.ok, (s.registry.dir || "") + (s.registry.ok ? "" : " · проверка нашла проблему, смотри ниже"))),
      visionBlock(s.vision || {}),
      h("h3", { style: "margin:18px 0 6px" }, "Проверка набора"), log,
      h("div", { class: "btn-row" },
        h("button", { class: "btn", onclick: async () => { try { const r = await api("/api/admin/rebuild", { method: "POST" }); log.textContent = r.log; toast("Реестр пересобран"); } catch (e) { log.textContent = e.message; } } }, "Пересобрать реестр"),
        h("button", { class: "btn", disabled: !s.skills_sync_dir, title: s.skills_sync_dir || "Впиши HERMES_SKILLS_DIR в .env", onclick: async () => { try { const r = await api("/api/admin/sync-skills", { method: "POST" }); toast(`Скопировано навыков: ${r.copied} → ${r.to}`, 5000); } catch (e) { toast(e.message, 5000); } } }, "Отправить навыки в Hermes")),
      s.hermes.capabilities ? h("details", { style: "margin-top:14px" }, h("summary", {}, "Что умеет API Hermes"), h("pre", { class: "log" }, JSON.stringify(s.hermes.capabilities, null, 2))) : null);
  }

  function visionBlock(v) {
    const sub = h("div", { class: "sub" });
    const proxyLine = h("div", { class: "sub" });
    const badge = h("span", { class: "badge" });
    const fill = (x) => {
      const chain = (x.chain || []).join(", ") || "нет";
      sub.textContent = `Основная: ${x.primary || "по умолчанию"} · запасные (только бесплатные): ${chain}` +
        (x.status ? ` · ${x.status}` : "") + (x.backup ? ` · копия старого файла: ${x.backup}` : "") +
        (x.read_error ? ` · ${x.read_error}` : "") + (x.auto === false ? " · автонастройка выключена (VISION_FALLBACK_AUTO=false)" : "");
      const px = x.proxy || {};
      const last = (px.last || [])[0];
      const lastTxt = last ? ` · последний раз: ${last.ok ? "прочитала " + last.model + " за " + last.sec + "s" : "не прочитано: " + (last.reason || "")}` : "";
      proxyLine.textContent = px.active
        ? `Картинки, которые агент смотрит сам (vision_analyze, скриншоты): через приложение, бесплатные модели по очереди${lastTxt}`
        : (px.enabled === false ? "Картинки агента: напрямую через Hermes (VISION_PROXY=false)"
          : "Картинки агента: пока напрямую через Hermes" + (x.proxy_status ? ` · ${x.proxy_status}` : ""));
      const ok = (x.chain || []).length > 0;
      badge.className = "badge " + (ok ? "ok" : "bad");
      badge.textContent = ok ? "есть запасные" : "нет запасных";
    };
    fill(v);
    const btn = h("button", { class: "btn", onclick: async () => {
      btn.disabled = true;
      try { const r = await api("/api/admin/vision-fallback", { method: "POST" }); fill(r); toast(r.status || "Готово", 5000); }
      catch (e) { toast(e.message, 6000); }
      finally { btn.disabled = false; }
    } }, "Обновить запасные модели");
    return h("div", { class: "list", style: "margin-top:10px" },
      h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, "Картинки (модель Hermes для фото)"), sub, proxyLine), badge, btn));
  }

  async function adminLogs() {
    const pre = h("pre", { class: "log", style: "max-height:62vh" }, "Загружаю…");
    const info = h("div", { class: "status-note" });
    const active = h("div", { class: "list", style: "margin-bottom:10px" });
    const mode = h("select", {}, h("option", { value: "" }, "Последние 400 строк"), h("option", { value: "warn" }, "Только проблемы (тишина, ошибки)"));
    const runIn = h("input", { placeholder: "номер ответа, например r3f9a2c", style: "max-width:240px" });
    let text = "";
    async function load() {
      try {
        const r = await api("/api/admin/logs?lines=400&level=" + mode.value + "&run=" + encodeURIComponent(runIn.value.trim()));
        text = r.text || "Пока пусто. Журнал пишется с этой версии: отправь сообщение и загляни сюда снова.";
        pre.textContent = text; pre.scrollTop = pre.scrollHeight;
        info.textContent = "Файл журнала: " + r.file;
        active.replaceChildren(...(r.active || []).map((a) => h("div", { class: "list-row" },
          h("div", { class: "grow" }, h("b", {}, "Сейчас работает ответ " + a.run_id), h("div", { class: "sub" }, `идёт ${fmtClock(a.elapsed)} · шаг: ${a.step} (${fmtClock(a.step_elapsed)}) · без новостей ${fmtClock(a.idle)}`)),
          h("button", { class: "btn small", onclick: () => { runIn.value = a.run_id; load(); } }, "Показать"))));
      } catch (e) { pre.textContent = e.message; }
    }
    load();
    return h("div", {},
      h("p", { class: "lead" }, "Здесь видно, что делал каждый ответ: движок, модель, каждый шаг со временем, тишина без новостей и ошибки. Если ответ завис, нажми «Скопировать» (или «Лог» под ответом) и пришли мне. Ключи и пароли в журнал не попадают."),
      active,
      h("div", { class: "btn-row", style: "flex-wrap:wrap;margin-bottom:8px" }, mode, runIn,
        h("button", { class: "btn", onclick: load }, "Обновить"),
        h("button", { class: "btn", onclick: () => copyText(text) }, "Скопировать"),
        h("a", { class: "btn", href: "/api/admin/logs/download", download: "" }, "Скачать файл"),
        h("button", { class: "btn", onclick: async () => { try { const r = await api("/api/admin/logs/open", { method: "POST" }); toast("Открыл папку " + r.dir, 4000); } catch (e) { toast(e.message, 6000); } } }, "Открыть папку")),
      pre, info);
  }

  async function adminUsers() {
    const users = await api("/api/admin/users");
    const u = h("input", { placeholder: "логин" }), p = h("input", { type: "password", placeholder: "пароль, от 8 символов" });
    const role = h("select", {}, h("option", { value: "user" }, "пользователь"), h("option", { value: "admin" }, "админ"));
    return h("div", {},
      h("div", { class: "notice" }, "Другие пользователи видят только свои чаты и проекты. Claude Code по подписке доступен только админу: подписка твоя, и Anthropic не разрешает пускать через неё других людей."),
      h("div", { class: "list" }, users.map((x) => h("div", { class: "list-row" }, h("div", { class: "grow" }, h("b", {}, x.username), h("div", { class: "sub" }, x.role === "admin" ? "админ" : "пользователь")),
        x.id !== S.me.id ? h("button", { class: "btn small danger", onclick: async () => { if (await dialog({ title: "Удалить пользователя?", text: x.username + " и все его чаты.", ok: "Удалить", danger: true })) { await api("/api/admin/users/" + x.id, { method: "DELETE" }); viewAdmin("users"); } } }, "Удалить") : h("span", { class: "badge ok" }, "это ты")))),
      h("div", { class: "card", style: "margin-top:16px;max-width:520px" }, h("h3", {}, "Добавить пользователя"),
        h("div", { class: "field" }, u), h("div", { class: "field" }, p), h("div", { class: "field" }, role),
        h("button", { class: "btn primary", onclick: async () => { try { await api("/api/admin/users", { method: "POST", body: { username: u.value, password: p.value, role: role.value } }); toast("Добавлен"); viewAdmin("users"); } catch (e) { toast(e.message); } } }, "Добавить")));
  }

  // ------------------------------------------------------------ редактор агента
  async function viewAgentEditor(id) {
    S.current = null;
    await reloadBootstrap();
    const isNew = id === "new";
    let data = { header: { metadata: { department: "tasks", lead: "main-assistant", skills: [] } }, body: "", file: "" };
    if (!isNew) { try { data = await api("/api/admin/agents/" + id); } catch (e) { toast(e.message); return go("#/admin/agents"); } }
    const meta = data.header.metadata || {};
    const skills = await api("/api/admin/skills");
    const f = {
      name: h("input", { value: isNew ? "" : data.header.name, disabled: !isNew, placeholder: "например seo-specialist" }),
      title: h("input", { value: meta.title || "", placeholder: "например SEO-специалист" }),
      description: h("textarea", { rows: 3, placeholder: "Что делает и когда его звать. По этой строке главный решает, кому отдать работу." }),
      department: h("select", {}, Object.entries(S.departments).map(([k, v]) => h("option", { value: k, selected: k === meta.department }, v))),
      lead: h("select", {}, h("option", { value: "" }, "— нет —"), S.agents.filter((a) => a.id !== id).map((a) => h("option", { value: a.id, selected: a.id === (meta.lead || "") }, `${a.number}. ${a.title}`))),
      engine: h("select", {}, h("option", { value: "" }, "как у всех (по умолчанию)"), S.engines.filter((e) => e.provider !== "hermes" && !e.restricted).map((e) => h("option", { value: e.id, selected: e.id === meta.engine }, e.label))),
      body: h("textarea", { class: "code", spellcheck: false }),
    };
    f.description.value = data.header.description || "";
    f.body.value = isNew ? "# Агент. Название\n\n> Подагент. Подчиняется главному ассистенту.\n\n## Роль\n\nКто он и за что отвечает.\n\n## Вход и выход\n\n- **Вход:** что главный передаёт в брифе.\n- **Выход:** что агент возвращает (Статус / Итог / Файлы / Не проверено / Вопрос).\n\n## Как работает\n\n1. Шаг.\n2. Шаг.\n3. Готово, когда: …\n\n## Правила\n\n- Не пишет Джавиду сам, не делает необратимых шагов без его «да».\n" : data.body;
    const picked = new Set(meta.skills || []);
    const skillBox = h("div", { style: "display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:4px;max-height:260px;overflow:auto;border:1px solid var(--line);border-radius:10px;padding:8px" },
      skills.map((s) => h("label", { title: s.description, style: "display:flex;gap:6px;align-items:flex-start;font-size:13px" },
        h("input", { type: "checkbox", checked: picked.has(s.id), onchange: (e) => e.target.checked ? picked.add(s.id) : picked.delete(s.id) }), s.id)));
    const out = h("pre", { class: "log hidden" });
    const save = async () => {
      out.classList.add("hidden");
      const body = { name: isNew ? f.name.value.trim() : id, title: f.title.value, description: f.description.value, department: f.department.value,
        lead: f.lead.value || null, skills: [...picked], engine: f.engine.value, body: f.body.value };
      try {
        const r = await api(isNew ? "/api/admin/agents" : "/api/admin/agents/" + id, { method: isNew ? "POST" : "PUT", body });
        toast("Сохранено, реестр пересобран"); await reloadBootstrap();
        if (isNew) go("#/admin/agent/" + r.id); else viewAgentEditor(id);
      } catch (e) { out.textContent = e.message; out.classList.remove("hidden"); }
    };
    const hist = isNew ? null : await api("/api/admin/history?file=" + encodeURIComponent(data.file)).catch(() => []);
    const main = h("main", { class: "main" }, topbar(isNew ? "Новый агент" : meta.title || id, [h("button", { class: "btn small", onclick: () => go("#/admin/tree") }, "← Схема")]),
      h("div", { class: "scroll" }, h("div", { class: "wrap page", style: "max-width:900px" },
        h("h2", {}, isNew ? "Новый агент" : `${meta.number}. ${meta.title}`),
        h("p", { class: "lead" }, isNew ? "Заполни поля и правила. Номер и версия поставятся сами." : `${data.file} · версия ${meta.version || 1}`),
        h("div", { class: "two" }, h("div", { class: "field" }, h("label", {}, "Имя (id)"), f.name, h("small", {}, "Латиница и дефис. После создания не меняется.")), h("div", { class: "field" }, h("label", {}, "Название"), f.title)),
        h("div", { class: "field" }, h("label", {}, "Описание"), f.description),
        h("div", { class: "two" }, h("div", { class: "field" }, h("label", {}, "Отдел"), f.department), h("div", { class: "field" }, h("label", {}, "Руководитель"), f.lead, h("small", {}, "Кто ставит ему задачи: главный или руководитель отдела."))),
        h("div", { class: "field" }, h("label", {}, "Своя модель"), f.engine, h("small", {}, "Обычно пусто. Например, проверяющему коду можно поставить более сильную модель.")),
        h("div", { class: "field" }, h("label", {}, `Навыки (${picked.size})`), skillBox, h("small", {}, "Нужен хотя бы один.")),
        h("div", { class: "field" }, h("label", {}, "Инструкция агента (Markdown)"), f.body, h("small", {}, "Нужен раздел «## Вход и выход». Старая версия сохранится в .history.")),
        out,
        h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: save }, isNew ? "Создать агента" : "Сохранить"),
          !isNew ? h("button", { class: "btn", onclick: async () => { const c = await api("/api/chats", { method: "POST", body: { agent_id: id, engine_id: S.defaultEngine } }); go("#/chat/" + c.id); } }, "Открыть чат с ним") : null,
          !isNew && id !== "main-assistant" ? h("button", { class: "btn danger", onclick: async () => { if (await dialog({ title: "Убрать агента?", text: "Файл переедет в my-duet/.trash, его можно вернуть.", ok: "Убрать", danger: true })) { try { await api("/api/admin/agents/" + id, { method: "DELETE" }); await reloadBootstrap(); go("#/admin/tree"); } catch (e) { toast(e.message, 6000); } } } }, "Убрать") : null),
        hist && hist.length ? historyBlock(data.file, hist, () => viewAgentEditor(id)) : null)));
    shell(main, "admin");
  }

  function historyBlock(file, hist, after) {
    return h("details", { style: "margin-top:22px" }, h("summary", {}, `Прошлые версии (${hist.length})`),
      h("div", { class: "list", style: "margin-top:8px" }, hist.map((x) => h("div", { class: "list-row" },
        h("div", { class: "grow" }, x.name, h("div", { class: "sub" }, fmtDate(x.saved_at))),
        h("button", { class: "btn small", onclick: async () => { const r = await api("/api/admin/history/view?backup=" + encodeURIComponent(x.rel)); dialog({ title: x.name, body: h("pre", { class: "log", style: "max-height:60vh" }, r.text), ok: "Закрыть", cancel: null }); } }, "Посмотреть"),
        h("button", { class: "btn small", onclick: async () => { if (await dialog({ title: "Вернуть эту версию?", text: "Текущая сохранится в истории.", ok: "Вернуть" })) { try { await api("/api/admin/restore", { method: "POST", body: { file, backup: x.rel } }); toast("Возвращено"); after(); } catch (e) { toast(e.message, 6000); } } } }, "Вернуть")))));
  }

  // ------------------------------------------------------------ редактор навыка
  async function viewSkillEditor(id) {
    S.current = null;
    const isNew = id === "new";
    let data = { header: { metadata: {} }, body: "", file: "" };
    if (!isNew) { try { data = await api("/api/admin/skills/" + id); } catch (e) { toast(e.message); return go("#/admin/skills"); } }
    const name = h("input", { value: isNew ? "" : id, disabled: !isNew, placeholder: "например price-check" });
    const desc = h("textarea", { rows: 3, placeholder: "Что делает навык и когда его брать. Начни с действия: «Сделать…», «Разобрать…»." });
    desc.value = data.header.description || "";
    const body = h("textarea", { class: "code", spellcheck: false });
    body.value = isNew ? "# Новый навык\n\n## Когда брать\n\n## Шаги\n\n1.\n2.\n3.\n\n## Готово, когда\n\n## Пример хорошего ответа\n\n## Типичные ошибки\n" : data.body;
    const out = h("pre", { class: "log hidden" });
    const usedBy = (data.header.metadata || {}).used_by || [];
    const hist = isNew ? null : await api("/api/admin/history?file=" + encodeURIComponent(data.file)).catch(() => []);
    const main = h("main", { class: "main" }, topbar(isNew ? "Новый навык" : id, [h("button", { class: "btn small", onclick: () => go("#/admin/skills") }, "← Навыки")]),
      h("div", { class: "scroll" }, h("div", { class: "wrap page", style: "max-width:900px" },
        h("h2", {}, isNew ? "Новый навык" : id),
        h("p", { class: "lead" }, isNew ? "После создания отметь его у нужных агентов в их карточках." : `${data.file} · у агентов: ${usedBy.join(", ") || "ни у кого"}`),
        h("div", { class: "field" }, h("label", {}, "Имя (id)"), name),
        h("div", { class: "field" }, h("label", {}, "Описание"), desc),
        h("div", { class: "field" }, h("label", {}, "Текст навыка (Markdown)"), body),
        out,
        h("div", { class: "btn-row" },
          h("button", { class: "btn primary", onclick: async () => {
            out.classList.add("hidden");
            try { const r = await api(isNew ? "/api/admin/skills" : "/api/admin/skills/" + id, { method: isNew ? "POST" : "PUT", body: { name: isNew ? name.value.trim() : id, description: desc.value, body: body.value } }); toast("Сохранено"); go("#/admin/skill/" + r.id); if (!isNew) viewSkillEditor(id); }
            catch (e) { out.textContent = e.message; out.classList.remove("hidden"); }
          } }, isNew ? "Создать навык" : "Сохранить"),
          !isNew ? h("button", { class: "btn danger", onclick: async () => { if (await dialog({ title: "Убрать навык?", text: "Папка переедет в my-duet/.trash.", ok: "Убрать", danger: true })) { try { await api("/api/admin/skills/" + id, { method: "DELETE" }); go("#/admin/skills"); } catch (e) { toast(e.message, 6000); } } } }, "Убрать") : null),
        hist && hist.length ? historyBlock(data.file, hist, () => viewSkillEditor(id)) : null)));
    shell(main, "admin");
  }

  // ------------------------------------------------------------ старт
  boot();
})();
