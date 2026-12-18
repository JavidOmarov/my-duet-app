"""Движки: Hermes (его API-сервер) и Claude Code (установленная у тебя программа, твой вход).

Оба отдают одинаковые события:
  {"type": "delta", "text": "..."}                    кусок ответа
  {"type": "tool", "name": "...", "detail": "..."}     ИИ запустил инструмент
  {"type": "session", "cc_session_id": "..."}          id сессии Claude Code для продолжения чата
  {"type": "usage", "usage": {...}, "model": "..."}     токены (и цена у OpenRouter), если движок их прислал
  {"type": "cc_rate_limit", "info": {...}}             состояние лимита подписки Claude Code
  {"type": "rate_limited", "info": {...}}              отказ 429 с заголовками X-RateLimit-*
  {"type": "error", "message": "..."}
  {"type": "done"}
"""
import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import AsyncIterator

import httpx

from . import config
from .runlog import NO_TRACE

TOOL_KEYS = ("tool", "name", "tool_name", "label", "function")


# ---------------------------------------------------------------- Hermes

def _hermes_headers(session_id: str, user: dict) -> dict:
    h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if config.HERMES_API_KEY:
        h["Authorization"] = f"Bearer {config.HERMES_API_KEY}"
    if config.ENGINE_MODE == "hermes":
        # Одна сессия Hermes на один чат приложения, долговременная память — общая для пользователя.
        if config.HERMES_SEND_SESSION_ID:
            # Hermes берёт историю чата из своей базы (с вызовами инструментов и их результатами), а не из запроса.
            # false — Hermes берёт переписку, которую прислало приложение: только текст, запрос намного меньше.
            h["X-Hermes-Session-Id"] = f"myduet-{session_id}"
        h["X-Hermes-Session-Key"] = f"myduet:{user['username']}"[:256]
    return h


def _tool_from_payload(data) -> dict:
    if isinstance(data, dict):
        name = next((str(data[k]) for k in TOOL_KEYS if data.get(k)), "инструмент")
        detail = ""
        for k in ("preview", "message", "status", "args", "arguments", "input", "detail", "emoji"):
            if data.get(k):
                v = data[k]
                detail = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                break
        return {"type": "tool", "name": name, "detail": detail[:300]}
    return {"type": "tool", "name": "инструмент", "detail": str(data)[:300]}


def _msg_chars(messages: list[dict]) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            n += len(c)
        elif isinstance(c, list):
            n += sum(len(p.get("text", "")) for p in c if isinstance(p, dict))
    return n


async def hermes_stream(messages: list[dict], engine: dict | None, session_id: str, user: dict, trace=NO_TRACE) -> AsyncIterator[dict]:
    url = f"{config.HERMES_URL}/v1/chat/completions"
    body: dict = {"model": "hermes-agent", "messages": messages, "stream": True}
    if engine and engine.get("model") and engine.get("provider") not in ("hermes", "claude-code"):
        body["model"] = engine["model"]
        if config.ENGINE_MODE == "hermes":
            prov = engine.get("provider", "")
            body["provider"] = config.HERMES_PROVIDER_MAP.get(prov, prov)
    timeout = httpx.Timeout(config.HERMES_TIMEOUT, connect=10)
    trace.note(f"Hermes: POST {url} режим={config.ENGINE_MODE} модель={body['model']} провайдер={body.get('provider', '-')} "
               f"сообщений={len(messages)} символов={_msg_chars(messages)} таймаут чтения={config.HERMES_TIMEOUT:.0f}s")
    t_start = time.monotonic()
    seen_events: set = set()
    got_done = False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, json=body, headers=_hermes_headers(session_id, user)) as r:
                trace.note(f"Hermes ответил HTTP {r.status_code} через {time.monotonic() - t_start:.1f}s")
                if r.status_code != 200:
                    text = (await r.aread()).decode("utf-8", "replace")[:800]
                    trace.note(f"Hermes текст ошибки: {text[:400]}")
                    if r.status_code == 429:
                        rl = {k: r.headers.get(h) for k, h in (("limit", "x-ratelimit-limit"), ("remaining", "x-ratelimit-remaining"),
                                                                  ("reset", "x-ratelimit-reset"), ("retry_after", "retry-after"))}
                        yield {"type": "rate_limited", "info": rl}
                    yield {"type": "error", "message": _http_error(r.status_code, text)}
                    return
                event_name = ""
                usage, model_seen = None, ""
                async for line in r.aiter_lines():
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                        if event_name not in seen_events:
                            seen_events.add(event_name)
                            trace.note(f"Hermes: первое событие «{event_name[:60]}»")
                        else:
                            trace.alive()
                        continue
                    if not line.startswith("data:"):
                        if line == "":
                            event_name = ""
                        elif line.startswith(":"):
                            trace.alive()  # keepalive-комментарий SSE: Hermes жив, но ничего не прислал
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        got_done = True
                        trace.note("Hermes прислал [DONE]")
                        break
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if event_name == "hermes.tool.progress" or (isinstance(data, dict) and data.get("object") == "hermes.tool.progress"):
                        yield _tool_from_payload(data)
                        continue
                    if isinstance(data, dict):
                        # Токены: OpenAI-совместимый ответ кладёт usage в последний кусок (OpenRouter — вместе с cost).
                        u = data.get("usage") or ((data.get("response") or {}).get("usage") if isinstance(data.get("response"), dict) else None)
                        if isinstance(u, dict):
                            usage = u
                        if isinstance(data.get("model"), str) and data["model"] and data["model"] != "hermes-agent":
                            model_seen = data["model"]
                    if isinstance(data, dict) and data.get("error"):
                        err = data["error"]
                        trace.note(f"Hermes прислал ошибку в потоке: {str(err)[:400]}")
                        if usage:
                            yield {"type": "usage", "usage": usage, "model": model_seen}
                        yield {"type": "error", "message": err.get("message", str(err)) if isinstance(err, dict) else str(err)}
                        return
                    got = False
                    for ch in (data.get("choices") or []) if isinstance(data, dict) else []:
                        delta = ch.get("delta") or {}
                        if delta.get("content"):
                            got = True
                            yield {"type": "delta", "text": delta["content"]}
                        thought = delta.get("reasoning") or delta.get("reasoning_content")
                        if isinstance(thought, str) and thought:
                            got = True
                            trace.thinking(len(thought))
                        if ch.get("finish_reason"):
                            trace.note(f"модель закончила: finish_reason={ch['finish_reason']}")
                    if not got:
                        trace.alive()
                if not got_done:
                    trace.note("Hermes закрыл поток без [DONE] (ответ мог оборваться)", 30)
                if usage or model_seen:
                    yield {"type": "usage", "usage": usage, "model": model_seen}
    except httpx.ConnectError as exc:
        trace.note(f"Hermes: нет соединения ({type(exc).__name__}: {exc})", 40)
        yield {"type": "error", "message": f"Hermes не отвечает по адресу {config.HERMES_URL}. Запусти его командой «hermes gateway» и проверь API_SERVER_ENABLED=true в ~/.hermes/.env."}
        return
    except httpx.ReadTimeout:
        trace.note(f"Hermes: таймаут чтения, {config.HERMES_TIMEOUT:.0f}s не было ни одной строки", 40)
        yield {"type": "error", "message": f"Hermes молчал {config.HERMES_TIMEOUT:.0f} секунд, ответ остановлен (HERMES_TIMEOUT в .env)."}
        return
    except httpx.TimeoutException as exc:
        trace.note(f"Hermes: таймаут ({type(exc).__name__})", 40)
        yield {"type": "error", "message": f"Hermes не ответил вовремя ({type(exc).__name__})."}
        return
    except httpx.HTTPError as exc:
        trace.note(f"Hermes: связь оборвалась ({type(exc).__name__}: {exc})", 40)
        yield {"type": "error", "message": f"Связь с Hermes оборвалась посреди ответа ({type(exc).__name__}). Проверь окно Hermes: возможно, он упал или перезапустился."}
        return
    yield {"type": "done"}


def _http_error(status: int, text: str) -> str:
    if status == 401:
        return "Hermes не принял ключ. Сверь HERMES_API_KEY в .env приложения с API_SERVER_KEY в ~/.hermes/.env."
    if status == 402:
        return "OpenRouter отказал (402): на балансе минус или нет кредитов. Даже бесплатные модели не работают при минусовом балансе."
    if status == 429:
        return "Лимит запросов модели исчерпан (429). У бесплатных моделей OpenRouter — 20 в минуту и дневной лимит. Подожди или выбери другую модель."
    return f"Ошибка движка {status}: {text}"


async def hermes_status() -> dict:
    out = {"url": config.HERMES_URL, "mode": config.ENGINE_MODE, "ok": False}
    headers = {"Authorization": f"Bearer {config.HERMES_API_KEY}"} if config.HERMES_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            if config.ENGINE_MODE == "hermes":
                r = await client.get(f"{config.HERMES_URL}/health")
                out["ok"] = r.status_code == 200
                out["health"] = r.text[:200]
                r2 = await client.get(f"{config.HERMES_URL}/v1/capabilities", headers=headers)
                if r2.status_code == 200:
                    out["capabilities"] = r2.json()
                elif r2.status_code == 401:
                    out["key_problem"] = True
            else:
                r = await client.get(f"{config.HERMES_URL}/models", headers=headers)
                out["ok"] = r.status_code == 200
    except Exception as exc:
        out["error"] = str(exc)[:200]
    return out


# ---------------------------------------------------------------- Claude Code

def claude_bin() -> str | None:
    found = shutil.which(config.CLAUDE_CODE_BIN)
    if found:
        return found
    p = Path(os.path.expanduser(config.CLAUDE_CODE_BIN))
    if p.exists():
        return str(p)
    # Обычное место после установки install.ps1 / install.sh, если оно ещё не попало в PATH.
    for cand in (Path.home() / ".local" / "bin" / "claude.exe", Path.home() / ".local" / "bin" / "claude"):
        if config.CLAUDE_CODE_BIN == "claude" and cand.exists():
            return str(cand)
    return None


async def claude_status() -> dict:
    out = {"enabled": config.CLAUDE_CODE_ENABLED, "found": False}
    b = claude_bin()
    if not b:
        return out
    out["found"] = True
    out["path"] = b
    try:
        proc = await asyncio.create_subprocess_exec(b, "--version", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        out["version"] = stdout.decode("utf-8", "replace").strip()[:100]
    except Exception as exc:
        out["error"] = str(exc)[:200]
    return out


def _tool_detail(inp) -> str:
    if not isinstance(inp, dict):
        return ""
    for k in ("command", "file_path", "pattern", "url", "query", "description", "prompt"):
        if inp.get(k):
            return str(inp[k])[:300]
    return json.dumps(inp, ensure_ascii=False)[:300]


async def claude_stream(prompt: str, system_add: str, model: str, resume_id: str, cwd: Path, trace=NO_TRACE) -> AsyncIterator[dict]:
    """Запускает `claude -p` с твоим собственным входом. Приложение не трогает ключи и токены Claude."""
    b = claude_bin()
    if not b:
        yield {"type": "error", "message": f"Не нашёл программу Claude Code («{config.CLAUDE_CODE_BIN}»). Установи её и войди: в терминале набери claude и пройди вход."}
        return
    sys_file = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8",
                                           dir=config.DATA_DIR / "claude-code")
    sys_file.write(system_add)
    sys_file.close()
    args = [b, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--append-system-prompt-file", sys_file.name,
            "--permission-mode", config.CLAUDE_CODE_PERMISSION_MODE]
    if config.CLAUDE_CODE_ALLOWED_TOOLS:
        args += ["--allowedTools", config.CLAUDE_CODE_ALLOWED_TOOLS]
    if config.CLAUDE_CODE_NO_PROMPTS:
        args += ["--permission-prompts", "none"]
    if model:
        args += ["--model", model]
    if resume_id:
        args += ["--resume", resume_id]
    env = dict(os.environ)
    # Важно: ключ API не передаём, чтобы Claude Code работал по твоей подписке, а не по ключу.
    env.pop("ANTHROPIC_API_KEY", None)
    cwd.mkdir(parents=True, exist_ok=True)
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP, чтобы можно было остановить
    flags = [a for a in args[1:] if a != sys_file.name]
    trace.note(f"Claude Code: запуск, промпт {len(prompt)} символов, добавка к системному {len(system_add)} символов, "
               f"таймаут тишины {config.CLAUDE_CODE_TIMEOUT:.0f}s, папка {cwd}")
    trace.note(f"Claude Code: команда {b} {' '.join(flags)}")
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=str(cwd), env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=16 * 1024 * 1024, **kwargs,
    )
    trace.note(f"Claude Code: процесс запущен, pid={proc.pid}")
    stderr_tail: list[str] = []
    stderr_count = [0]

    async def drain_stderr():
        # stderr читаем всё время: если его не читать, буфер переполнится и Claude Code встанет намертво.
        while True:
            ln = await proc.stderr.readline()
            if not ln:
                return
            s = ln.decode("utf-8", "replace").rstrip()
            if s:
                stderr_tail.append(s)
                del stderr_tail[:-30]
                stderr_count[0] += 1
                n = stderr_count[0]
                if n <= 40:  # первые строки целиком, дальше только счётчик, чтобы не раздувать журнал
                    trace.note("Claude Code stderr: " + s[:300])
                elif n % 500 == 0:
                    trace.note(f"Claude Code stderr: уже {n} строк, последняя: {s[:200]}")
                else:
                    trace.alive()

    err_task = asyncio.create_task(drain_stderr())
    streamed = False
    got_result = False
    open_tools: dict = {}
    try:
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        while True:
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=config.CLAUDE_CODE_TIMEOUT)
            except asyncio.TimeoutError:
                pending = ", ".join(f"{v} ({time.monotonic() - t0:.0f}s)" for v, t0 in open_tools.values()) or "нет"
                trace.note(f"Claude Code молчит {config.CLAUDE_CODE_TIMEOUT:.0f}s, останавливаю. Незакрытые инструменты: {pending}", 40)
                yield {"type": "error", "message": f"Claude Code молчал {config.CLAUDE_CODE_TIMEOUT:.0f} секунд, я его остановил (CLAUDE_CODE_TIMEOUT в .env)."}
                return
            if not line:
                trace.note("Claude Code закрыл вывод")
                break
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                trace.note("Claude Code: строка не JSON: " + line.decode("utf-8", "replace")[:200])
                continue
            t = ev.get("type")
            if t != "stream_event":
                trace.alive()
            if t == "system" and ev.get("subtype") == "init":
                trace.note(f"Claude Code готов: модель={ev.get('model')} инструментов={len(ev.get('tools') or [])} "
                           f"MCP={[m.get('name') + ':' + str(m.get('status')) for m in (ev.get('mcp_servers') or []) if isinstance(m, dict)]}")
            elif t == "system" and ev.get("subtype") not in (None, "init"):
                trace.note(f"Claude Code system/{ev.get('subtype')}")
            if t == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
                yield {"type": "session", "cc_session_id": ev["session_id"]}
            elif t == "system" and ev.get("subtype") == "api_retry":
                yield {"type": "tool", "name": "повтор запроса", "detail": f"попытка {ev.get('attempt')}: {ev.get('error', '')}"}
            elif t == "stream_event":
                if ev.get("parent_tool_use_id"):
                    trace.alive()
                    continue
                d = (ev.get("event") or {}).get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    streamed = True
                    yield {"type": "delta", "text": d["text"]}
                else:
                    trace.alive()
            elif t == "user":
                for block in (ev.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        name, t0 = open_tools.pop(block.get("tool_use_id"), ("инструмент", None))
                        c = block.get("content")
                        size = len(c) if isinstance(c, str) else len(json.dumps(c, ensure_ascii=False)) if c else 0
                        took = f" за {time.monotonic() - t0:.1f}s" if t0 else ""
                        trace.note(f"инструмент «{name}» вернул результат{took}: {size} символов"
                                   + (" (ОШИБКА)" if block.get("is_error") else "")
                                   + (" [подагент]" if ev.get("parent_tool_use_id") else ""))
            elif t == "assistant":
                for block in (ev.get("message") or {}).get("content") or []:
                    if block.get("type") == "tool_use":
                        open_tools[block.get("id")] = (block.get("name", "инструмент"), time.monotonic())
                        if ev.get("parent_tool_use_id"):
                            trace.note(f"подагент запустил «{block.get('name')}»: {_tool_detail(block.get('input'))[:200]}")
                            continue
                        yield {"type": "tool", "name": block.get("name", "инструмент"), "detail": _tool_detail(block.get("input"))}
            elif t == "rate_limit_event" and isinstance(ev.get("rate_limit_info"), dict):
                yield {"type": "cc_rate_limit", "info": ev["rate_limit_info"]}
            elif t == "result":
                got_result = True
                mu = ev.get("modelUsage") if isinstance(ev.get("modelUsage"), dict) else {}
                main_model = max(mu, key=lambda k: (mu[k] or {}).get("outputTokens", 0) if isinstance(mu[k], dict) else 0) if mu else ""
                yield {"type": "usage", "usage": ev.get("usage"), "model": main_model or model,
                       "api_equiv_usd": ev.get("total_cost_usd"), "api_calls": ev.get("num_turns")}
                if ev.get("session_id"):
                    yield {"type": "session", "cc_session_id": ev["session_id"]}
                if ev.get("is_error") or (ev.get("subtype") and ev.get("subtype") != "success"):
                    msg = ev.get("result") or ev.get("subtype") or "ошибка"
                    yield {"type": "error", "message": _claude_error(str(msg))}
                elif not streamed and ev.get("result"):
                    yield {"type": "delta", "text": ev["result"]}
        try:
            await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.TimeoutError:
            trace.note("Claude Code закрыл вывод, но не завершился за 30s, останавливаю процесс", 30)
            _stop(proc)
        try:
            await asyncio.wait_for(err_task, timeout=5)
        except (asyncio.TimeoutError, Exception):
            pass
        trace.note(f"Claude Code завершился, код {proc.returncode}" + (f"; строк в stderr: {stderr_count[0]}" if stderr_count[0] else ""))
        if not got_result:
            err = "\n".join(stderr_tail).strip()[-800:]
            yield {"type": "error", "message": _claude_error(err or f"Claude Code завершился с кодом {proc.returncode}")}
            return
    except asyncio.CancelledError:
        trace.note("Claude Code: остановлено (нажали «Стоп» или закрыли программу)", 30)
        _stop(proc)
        raise
    finally:
        if proc.returncode is None:
            _stop(proc)
        if not err_task.done():
            err_task.cancel()
        try:
            os.unlink(sys_file.name)
        except OSError:
            pass
    yield {"type": "done"}


def _stop(proc) -> None:
    try:
        if sys.platform == "win32":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGINT)  # SIGINT аккуратно завершает ход
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _claude_error(msg: str) -> str:
    low = msg.lower()
    if "login" in low or "authenticat" in low or "/login" in low or "not logged" in low:
        return "Claude Code не залогинен. Открой терминал на этом компьютере, набери claude и войди в свой аккаунт. Приложение твой вход не трогает."
    if "unknown option" in low and "permission-prompts" in low:
        return "Твоя версия Claude Code старше 2.1.259. Обнови её (claude update) или поставь CLAUDE_CODE_NO_PROMPTS=false в .env."
    if "no conversation found" in low or "session" in low and "not found" in low:
        return "RESUME_FAILED:" + msg
    if "limit" in low and ("usage" in low or "session" in low or "reached" in low):
        return "Лимит подписки Claude на сейчас исчерпан. " + msg
    return "Claude Code: " + msg
