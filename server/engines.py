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
from pathlib import Path
from typing import AsyncIterator

import httpx

from . import config

TOOL_KEYS = ("tool", "name", "tool_name", "label", "function")


# ---------------------------------------------------------------- Hermes

def _hermes_headers(session_id: str, user: dict) -> dict:
    h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if config.HERMES_API_KEY:
        h["Authorization"] = f"Bearer {config.HERMES_API_KEY}"
    if config.ENGINE_MODE == "hermes":
        # Одна сессия Hermes на один чат приложения, долговременная память — общая для пользователя.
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


async def hermes_stream(messages: list[dict], engine: dict | None, session_id: str, user: dict) -> AsyncIterator[dict]:
    url = f"{config.HERMES_URL}/v1/chat/completions"
    body: dict = {"model": "hermes-agent", "messages": messages, "stream": True}
    if engine and engine.get("model") and engine.get("provider") not in ("hermes", "claude-code"):
        body["model"] = engine["model"]
        if config.ENGINE_MODE == "hermes":
            prov = engine.get("provider", "")
            body["provider"] = config.HERMES_PROVIDER_MAP.get(prov, prov)
    timeout = httpx.Timeout(config.HERMES_TIMEOUT, connect=10)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, json=body, headers=_hermes_headers(session_id, user)) as r:
                if r.status_code != 200:
                    text = (await r.aread()).decode("utf-8", "replace")[:800]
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
                        continue
                    if not line.startswith("data:"):
                        if line == "":
                            event_name = ""
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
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
                        if usage:
                            yield {"type": "usage", "usage": usage, "model": model_seen}
                        yield {"type": "error", "message": err.get("message", str(err)) if isinstance(err, dict) else str(err)}
                        return
                    for ch in (data.get("choices") or []) if isinstance(data, dict) else []:
                        delta = ch.get("delta") or {}
                        if delta.get("content"):
                            yield {"type": "delta", "text": delta["content"]}
                if usage or model_seen:
                    yield {"type": "usage", "usage": usage, "model": model_seen}
    except httpx.ConnectError:
        yield {"type": "error", "message": f"Hermes не отвечает по адресу {config.HERMES_URL}. Запусти его командой «hermes gateway» и проверь API_SERVER_ENABLED=true в ~/.hermes/.env."}
        return
    except httpx.ReadTimeout:
        yield {"type": "error", "message": "Hermes долго не отвечает. Ответ остановлен по таймауту HERMES_TIMEOUT."}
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


async def claude_stream(prompt: str, system_add: str, model: str, resume_id: str, cwd: Path) -> AsyncIterator[dict]:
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
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=str(cwd), env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=16 * 1024 * 1024, **kwargs,
    )
    streamed = False
    got_result = False
    try:
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        while True:
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=config.CLAUDE_CODE_TIMEOUT)
            if not line:
                break
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = ev.get("type")
            if t == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
                yield {"type": "session", "cc_session_id": ev["session_id"]}
            elif t == "system" and ev.get("subtype") == "api_retry":
                yield {"type": "tool", "name": "повтор запроса", "detail": f"попытка {ev.get('attempt')}: {ev.get('error', '')}"}
            elif t == "stream_event" and not ev.get("parent_tool_use_id"):
                d = (ev.get("event") or {}).get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    streamed = True
                    yield {"type": "delta", "text": d["text"]}
            elif t == "assistant":
                for block in (ev.get("message") or {}).get("content") or []:
                    if block.get("type") == "tool_use":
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
        await proc.wait()
        if not got_result:
            err = (await proc.stderr.read()).decode("utf-8", "replace").strip()[:800]
            yield {"type": "error", "message": _claude_error(err or f"Claude Code завершился с кодом {proc.returncode}")}
            return
    except (asyncio.CancelledError, asyncio.TimeoutError):
        _stop(proc)
        raise
    finally:
        if proc.returncode is None:
            _stop(proc)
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
