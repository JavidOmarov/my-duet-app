"""Поддельный API-сервер Hermes для проверки приложения без настоящего Hermes.

Повторяет то, что описано в документации Hermes: /health, /v1/capabilities, /v1/models,
/v1/chat/completions со стримингом SSE, событием hermes.tool.progress и [DONE].
Запуск: python tests/mock_hermes.py 18642
"""
import json
import os
import sys
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
import uvicorn

KEY = "testkey"
app = FastAPI()
LOG = []


def _auth(req: Request):
    return req.headers.get("authorization") == f"Bearer {KEY}"


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/capabilities")
async def caps(req: Request):
    if not _auth(req):
        return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
    return {"endpoints": ["/v1/chat/completions", "/v1/responses", "/v1/runs"], "mock": True}


@app.get("/v1/models")
async def models(req: Request):
    return {"data": [{"id": "hermes-agent", "object": "model"}]}


@app.get("/_log")
async def log():
    return LOG


@app.post("/v1/chat/completions")
async def chat(req: Request):
    if not _auth(req):
        return JSONResponse({"error": {"message": "Invalid API key"}}, status_code=401)
    body = await req.json()
    LOG.append({"body": body, "session_id": req.headers.get("x-hermes-session-id"),
                "session_key": req.headers.get("x-hermes-session-key")})
    last = body["messages"][-1]["content"]
    if isinstance(last, list) and any(p.get("type") == "image_url" for p in last) and os.environ.get("MOCK_HERMES_HOME"):
        # Как настоящий Hermes: модель для картинок ответила 503, он перешёл на запасную и записал это в logs/agent.log.
        logs = os.path.join(os.environ["MOCK_HERMES_HOME"], "logs")
        os.makedirs(logs, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S") + ",123"
        with open(os.path.join(logs, "agent.log"), "a", encoding="utf-8") as f:
            f.write(f"{ts} INFO run_agent: Turn started\n")
            f.write(f"{ts} INFO agent.auxiliary_client: Auxiliary vision: provider overloaded on openrouter "
                    "(Error code: 503 - content safety screening is temporarily unavailable), trying fallback\n")
            f.write(f"{ts} INFO agent.auxiliary_client: Auxiliary vision: provider overloaded on openrouter "
                    "— configured fallback to fallback_chain[0](openrouter) (google/gemma-4-31b-it:free)\n")
    if isinstance(last, list):
        last = " ".join(p.get("text", "") for p in last if p.get("type") == "text")
    slow = "медленно" in last
    if "зависни" in last:
        # Сложная задача: инструмент, потом долго только keepalive и рассуждения, потом ответ.
        async def hang():
            import asyncio
            yield "event: hermes.tool.progress\n" + "data: " + json.dumps({"tool": "terminal", "preview": "python big_job.py"}) + "\n\n"
            for _ in range(8):
                await asyncio.sleep(0.5)
                yield ": keepalive\n\n"
            for _ in range(3):
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"reasoning": "думаю..."}}]}) + "\n\n"
            yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "Готово после долгой работы."}}]}, ensure_ascii=False) + "\n\n"
            yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(hang(), media_type="text/event-stream")
    if "молчи" in last:
        async def silent():
            import asyncio
            yield "event: hermes.tool.progress\n" + "data: " + json.dumps({"tool": "browser_navigate", "preview": "example.com"}) + "\n\n"
            await asyncio.sleep(3.2)  # ни байта: так выглядит настоящее зависание
            yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "Проснулся."}}]}, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(silent(), media_type="text/event-stream")
    if "оборви" in last:
        async def cut():
            yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "Начал и "}}]}, ensure_ascii=False) + "\n\n"
        return StreamingResponse(cut(), media_type="text/event-stream")
    words = ["Привет", "! ", "Ты ", "написал: ", last[:40], ". ", "Модель: ", str(body.get("model")), "."]

    async def gen():
        yield "event: hermes.tool.progress\n" + "data: " + json.dumps({"tool": "web_search", "emoji": "🔎", "label": "ищу"}) + "\n\n"
        for i, w in enumerate(words * (20 if slow else 1)):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": int(time.time()), "model": "hermes-agent",
                     "choices": [{"index": 0, "delta": {"content": w}, "finish_reason": None}]}
            yield "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
            if slow:
                import asyncio
                await asyncio.sleep(0.15)
        yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\n"
        # Последний кусок с расходом, как у OpenRouter: токены, а у выбранной модели ещё и цена.
        usage = {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500,
                 "prompt_tokens_details": {"cached_tokens": 200}}
        model = body.get("model")
        if model != "hermes-agent":
            usage["cost"] = 0 if str(model).endswith(":free") else 0.0123
        yield "data: " + json.dumps({"id": "x", "object": "chat.completion.chunk", "model": model, "choices": [], "usage": usage}) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


# --- поддельный OpenRouter для вкладки «Расход»: /or/key и /or/credits
OR_KEY, OR_MGMT = "or-test-key", "or-mgmt-key"


@app.get("/or/key")
async def or_key(req: Request):
    if req.headers.get("authorization") != f"Bearer {OR_KEY}":
        return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
    return {"data": {"label": "test", "usage": 12.5, "usage_daily": 0.5, "usage_weekly": 3.25, "usage_monthly": 9.0,
                     "limit": None, "limit_remaining": None, "is_free_tier": False,
                     "free_model_daily_requests": {"limit": 1000, "remaining": 958, "used": 42}}}


@app.get("/or/models")
async def or_models():
    # Список моделей OpenRouter: две бесплатные с картинками, одна платная с картинками, одна бесплатная без картинок.
    def m(mid, ins):
        return {"id": mid, "architecture": {"input_modalities": ins, "output_modalities": ["text"]}}
    return {"data": [m("nvidia/nemotron-3.5-super-vl:free", ["text", "image"]),
                     m("google/gemma-4-31b-it:free", ["text", "image"]),
                     m("openai/gpt-9-vision", ["text", "image"]),
                     m("acme/vision-lite:free", ["image", "text"]),
                     m("nvidia/nemotron-3-ultra:free", ["text"])]}


@app.get("/or/credits")
async def or_credits(req: Request):
    if req.headers.get("authorization") != f"Bearer {OR_MGMT}":
        return JSONResponse({"error": {"message": "Only management keys can perform this operation."}}, status_code=403)
    return {"data": {"total_credits": 20.0, "total_usage": 12.5}}


# --- поддельный OpenRouter для утренней сводки: обычный (не потоковый) ответ
OR_FAIL = {"on": False}
VISION_MODE = {"day_limit": False}


@app.post("/_vision_day_limit")
async def vision_day_limit(req: Request):
    VISION_MODE["day_limit"] = bool((await req.json()).get("on"))
    return {"ok": True}


@app.post("/or/chat/completions")
async def or_chat(req: Request):
    if req.headers.get("authorization") != f"Bearer {OR_KEY}":
        return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
    body = await req.json()
    msgs = body.get("messages") or []
    if any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in msgs):
        # Чтение фото: NVIDIA — 503 (как у Javid), Gemma — 429 upstream, третья модель читает.
        model = body.get("model")
        LOG.append({"or_vision": model})
        if VISION_MODE["day_limit"]:
            return JSONResponse({"error": {"message": "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day", "code": 429}}, status_code=429)
        if model == "nvidia/nemotron-3.5-super-vl:free":
            return JSONResponse({"error": {"message": "Provider returned error", "code": 503, "metadata": {
                "raw": '{"error":{"message":"content safety screening is temporarily unavailable"}}', "provider_name": "Nvidia"}}}, status_code=503)
        if model == "google/gemma-4-31b-it:free":
            return JSONResponse({"error": {"message": "Provider returned error", "code": 429, "metadata": {
                "raw": "google/gemma-4-31b-it:free is temporarily rate-limited upstream."}}}, status_code=429)
        if model == "acme/vision-lite:free":
            return {"model": model, "choices": [{"message": {"role": "assistant", "content": "На картинке серверный шкаф, надпись RACK-42."}}]}
        return JSONResponse({"error": {"message": "No endpoints found that support image input", "code": 404}}, status_code=404)
    LOG.append({"or_chat": body})
    if OR_FAIL["on"]:
        return JSONResponse({"error": {"message": "Rate limit exceeded: free-models-per-day"}}, status_code=429,
                            headers={"X-RateLimit-Limit": "50", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1900000000000"})
    text = ("**Админ, доброе утро**\nНиже то, на что я бы взглянул первым.\n\n"
            "- **[T-001 Упаковать профиль](#/tasks/T-001)**\n  Профиль ещё не упакован.\n\n"
            "**Важно:** Кабинет [Тестовый кабинет](https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=111) в льготном периоде. "
            "Подозрительная [ссылка](https://evil.example/login) и голая https://evil.example/pay")
    return {"id": "x", "model": body.get("model"), "choices": [{"message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 2500, "completion_tokens": 180, "cost": 0}}


@app.post("/_or_fail")
async def or_fail(req: Request):
    OR_FAIL["on"] = (await req.json()).get("on", False)
    return {"ok": True}


# --- поддельный календарь (iCal) и Meta Marketing API
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:1@test
DTSTAMP:20260101T000000Z
DTSTART:{start}
DTEND:{end}
SUMMARY:Созвон с клиентом салона
END:VEVENT
BEGIN:VEVENT
UID:2@test
DTSTAMP:20260101T000000Z
DTSTART:20200101T090000Z
DTEND:20200101T091500Z
RRULE:FREQ=DAILY
SUMMARY:Ежедневная планёрка
END:VEVENT
END:VCALENDAR
"""


@app.get("/cal.ics")
async def cal():
    import datetime as dt
    from fastapi.responses import Response
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    s = (now + dt.timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ")
    e = (now + dt.timedelta(hours=2)).strftime("%Y%m%dT%H%M%SZ")
    return Response(ICS.replace("{start}", s).replace("{end}", e).replace("\n", "\r\n"), media_type="text/calendar")


@app.get("/graph/v25.0/me/adaccounts")
async def meta_accounts(req: Request):
    if req.headers.get("authorization") != "Bearer meta-test":
        return JSONResponse({"error": {"message": "Invalid OAuth access token.", "code": 190}}, status_code=400)
    return {"data": [{"name": "Тестовый кабинет", "account_id": "111", "account_status": 9, "disable_reason": 0, "currency": "USD"},
                     {"name": "Рабочий кабинет", "account_id": "222", "account_status": 1, "disable_reason": 0, "currency": "USD"}]}


@app.get("/graph/v25.0/{act}/insights")
async def meta_insights(act: str):
    return {"data": [{"spend": "12.34"}]}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 18642, log_level="warning")
