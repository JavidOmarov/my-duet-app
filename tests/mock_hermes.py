"""Поддельный API-сервер Hermes для проверки приложения без настоящего Hermes.

Повторяет то, что описано в документации Hermes: /health, /v1/capabilities, /v1/models,
/v1/chat/completions со стримингом SSE, событием hermes.tool.progress и [DONE].
Запуск: python tests/mock_hermes.py 18642
"""
import json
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
    if isinstance(last, list):
        last = " ".join(p.get("text", "") for p in last if p.get("type") == "text")
    slow = "медленно" in last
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


@app.get("/or/credits")
async def or_credits(req: Request):
    if req.headers.get("authorization") != f"Bearer {OR_MGMT}":
        return JSONResponse({"error": {"message": "Only management keys can perform this operation."}}, status_code=403)
    return {"data": {"total_credits": 20.0, "total_usage": 12.5}}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 18642, log_level="warning")
