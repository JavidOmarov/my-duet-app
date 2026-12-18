"""Проверка правки config.yaml Hermes для запасных моделей картинок (без сети и без Hermes).

Запуск (из папки приложения):  python tests/vision_unit_test.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

import yaml

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="myduet-vision-"))
os.environ.setdefault("LOG_DIR", tempfile.mkdtemp(prefix="myduet-vision-logs-"))
os.environ.setdefault("APP_ENV_FILE", str(Path(os.environ["DATA_DIR"]) / "none.env"))

from server import vision  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("OK   " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


M = ["google/gemma-4-31b-it:free", "acme/x:free"]
WANT = [{"provider": "openrouter", "model": m} for m in M]


def chain_of(text):
    return ((yaml.safe_load(text).get("auxiliary") or {}).get("vision") or {}).get("fallback_chain")


def tmpfile(text, bom=False, crlf=False):
    d = Path(tempfile.mkdtemp(prefix="hermes-"))
    p = d / "config.yaml"
    if crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data)
    return p


# 1. Обычный конфиг с комментариями: vision есть, запасных нет.
base = ("# Hermes\nmodel:\n  default: nvidia/nemotron-3-ultra:free\n  provider: openrouter\n\n"
        "auxiliary:\n  # побочные задачи\n  vision:\n    provider: openrouter\n    model: nvidia/nemotron-3.5-super-vl:free  # фото\n"
        "    timeout: 120\n\n  compression:\n    provider: auto\nterminal:\n  backend: local\n")
new, what = vision.edit_config_text(base, "openrouter", M)
check("vision без запасных: список добавлен", chain_of(new) == WANT, new)
check("vision без запасных: комментарии и соседние блоки на месте",
      "# побочные задачи" in new and "# фото" in new and yaml.safe_load(new)["terminal"]["backend"] == "local"
      and yaml.safe_load(new)["auxiliary"]["compression"]["provider"] == "auto", new)

# 2. Повторный запуск с другим списком: заменяет только свой блок.
new2, _ = vision.edit_config_text(new, "openrouter", ["acme/y:free"])
check("свой список заменяется целиком", chain_of(new2) == [{"provider": "openrouter", "model": "acme/y:free"}]
      and new2.count(vision.MARK) == 1 and "timeout: 120" in new2, new2)

# 3. Чужой список (вписан руками) не трогаем.
own = base.replace("    timeout: 120\n", "    timeout: 120\n    fallback_chain:\n    - provider: nous\n      model: x\n")
new3, why = vision.edit_config_text(own, "openrouter", M)
check("ручной fallback_chain не трогается", new3 == "" and "свой список" in why, why)

# 4. Нет блока auxiliary вообще.
new4, _ = vision.edit_config_text("model:\n  default: a\n", "openrouter", M)
check("нет auxiliary: блок добавлен в конец", chain_of(new4) == WANT and yaml.safe_load(new4)["model"]["default"] == "a", new4)

# 5. auxiliary есть, vision нет.
new5, _ = vision.edit_config_text("auxiliary:\n  compression:\n    provider: auto\nx: 1\n", "openrouter", M)
check("нет vision: vision добавлен внутрь auxiliary", chain_of(new5) == WANT and yaml.safe_load(new5)["x"] == 1
      and yaml.safe_load(new5)["auxiliary"]["compression"]["provider"] == "auto", new5)

# 6. vision в одну строку — не трогаем.
new6, why6 = vision.edit_config_text("auxiliary:\n  vision: {provider: openrouter}\n", "openrouter", M)
check("vision в одну строку: не трогаем", new6 == "" and "одну строку" in why6, why6)

# 7. Отступ в 4 пробела.
four = "auxiliary:\n    vision:\n        provider: openrouter\n        model: m:free\nother: 2\n"
new7, _ = vision.edit_config_text(four, "openrouter", M)
check("отступ 4 пробела сохраняется", chain_of(new7) == WANT and yaml.safe_load(new7)["other"] == 2, new7)

# 8. Файл целиком: CRLF + BOM, копия рядом, free_only, второй запуск ничего не меняет.
p = tmpfile(base, bom=True, crlf=True)
r = vision.apply_chain(p, "openrouter", M)
raw = p.read_bytes()
cfg = yaml.safe_load(raw.decode("utf-8-sig"))
check("файл: записан, копия рядом", r["changed"] and Path(r["backup"]).exists(), r)
check("файл: BOM и CRLF сохранены", raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw and b"\n\n" not in raw.replace(b"\r\n", b""), raw[:80])
check("файл: free_only true, запасные на месте", cfg["auxiliary"]["free_only"] is True
      and cfg["auxiliary"]["vision"]["fallback_chain"] == WANT, cfg["auxiliary"])
r2 = vision.apply_chain(p, "openrouter", M)
check("файл: второй раз без изменений", not r2["changed"] and r2["ok"], r2)

# 9. Если ты сам вписал free_only: false — не меняем его.
p9 = tmpfile(base.replace("auxiliary:\n", "auxiliary:\n  free_only: false\n"))
vision.apply_chain(p9, "openrouter", M)
c9 = yaml.safe_load(p9.read_text(encoding="utf-8"))
check("free_only: false, вписанный руками, не меняется", c9["auxiliary"]["free_only"] is False and chain_of(p9.read_text()) == WANT, c9)

# 10. Только бесплатные: платные не попадают ни из .env, ни из списка OpenRouter.
os.environ["VISION_FALLBACK_MODELS"] = "openai/gpt-paid, google/gemma-4-31b-it:free"
picked = vision.pick_fallbacks("nvidia/nemotron-3.5-super-vl:free", ["openai/gpt-paid", "google/gemma-4-31b-it:free", "b/c:free"])
check("платная модель из .env и из списка OpenRouter отброшена", picked == ["google/gemma-4-31b-it:free", "b/c:free"], picked)
del os.environ["VISION_FALLBACK_MODELS"]
picked = vision.pick_fallbacks("google/gemma-4-31b-it:free", None)
check("без сети: свой список, без основной модели, не больше трёх",
      "google/gemma-4-31b-it:free" not in picked and len(picked) == 3 and all(m.endswith(":free") for m in picked), picked)

# 11. Журнал Hermes: берём только строки про картинки после начала ответа.
logp = Path(tempfile.mkdtemp()) / "agent.log"
old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3600))
now = time.strftime("%Y-%m-%d %H:%M:%S")
logp.write_text(
    f"{old},1 INFO agent.auxiliary_client: Auxiliary vision: provider overloaded on openrouter, trying fallback\n"
    f"{now},2 INFO run_agent: Turn started\n"
    f"{now},3 INFO agent.auxiliary_client: Auxiliary vision: provider overloaded on openrouter (Error code: 503), trying fallback\n"
    f"{now},4 WARNING agent.auxiliary_client: Auxiliary vision: provider overloaded on openrouter and all fallbacks exhausted\n",
    encoding="utf-8")
got = vision.vision_log_lines(time.time() - 5, path=logp)
check("журнал Hermes: старые строки и чужие не берутся", len(got) == 2 and "503" in got[0] and "exhausted" in got[1], got)

# 12. Чтение фото в приложении: очередь моделей, два круга, дневной лимит, ошибка внутри ответа 200.
import asyncio  # noqa: E402
import json  # noqa: E402
import httpx  # noqa: E402

vision._MODELS_CACHE.update(at=time.time(), data={
    "nvidia/nemotron-3.5-super-vl:free": {"in": ["text", "image"], "out": ["text"]},
    "google/gemma-4-31b-it:free": {"in": ["text", "image"], "out": ["text"]},
    "z/other-vl:free": {"in": ["image", "text"], "out": ["text"]},
    "openai/gpt-vision-paid": {"in": ["text", "image"], "out": ["text"]},
    "nvidia/nemotron-3-ultra-550b-a55b:free": {"in": ["text"], "out": ["text"]},
    "anthropic/claude-x": {"in": ["text", "image"], "out": ["text"]},
})
hp = tmpfile(base)
os.environ["HERMES_CONFIG_DIR"] = str(hp.parent)
vision.config.HERMES_CONFIG_DIR = str(hp.parent)
order = asyncio.run(vision.reader_models())
check("очередь: модель Hermes для картинок первой, потом бесплатные, платной нет, в конце openrouter/free",
      order[0] == "nvidia/nemotron-3.5-super-vl:free" and "openai/gpt-vision-paid" not in order and order[-1] == "openrouter/free"
      and "z/other-vl:free" in order and "nvidia/nemotron-3-ultra-550b-a55b:free" not in order, order)
check("видит ли модель картинки: Nemotron Ultra — нет, Claude — да, незнакомая — неизвестно",
      asyncio.run(vision.model_sees_images("nvidia/nemotron-3-ultra-550b-a55b:free")) is False
      and asyncio.run(vision.model_sees_images("anthropic/claude-x")) is True
      and asyncio.run(vision.model_sees_images("x/unknown")) is None)

img = Path(tempfile.mkdtemp()) / "p.png"
img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
calls = []
SCRIPT = {}


def handler(request):
    body = json.loads(request.content)
    m = body["model"]
    calls.append(m)
    step = SCRIPT.get(m, [])
    n = sum(1 for c in calls if c == m)
    st, payload = step[min(n, len(step)) - 1] if step else (404, {"error": {"message": "no"}})
    return httpx.Response(st, json=payload)


real_client = httpx.AsyncClient


def fake_client(*a, **k):
    k["transport"] = httpx.MockTransport(handler)
    return real_client(*a, **k)


vision.httpx.AsyncClient = fake_client
busy = (429, {"error": {"message": "Provider returned error", "metadata": {"raw": "temporarily rate-limited upstream"}}})
ok = (200, {"model": "m", "choices": [{"message": {"content": "Шкаф"}}]})
SCRIPT.clear()
SCRIPT.update({"a:free": [busy, ok], "b:free": [(503, {"error": {"message": "overloaded"}})] * 2})
calls.clear()
r = asyncio.run(vision.describe_image(img, "p.png", "что это", key="k", models=["a:free", "b:free"], pause_sec=0))
check("все заняты в первом круге -> второй круг, читает a", r["ok"] and r["text"] == "Шкаф" and calls == ["a:free", "b:free", "a:free"], (calls, r))
SCRIPT.clear()
SCRIPT.update({"a:free": [(429, {"error": {"message": "Rate limit exceeded: free-models-per-day"}})]})
calls.clear()
r = asyncio.run(vision.describe_image(img, "p.png", "", key="k", models=["a:free", "b:free"], pause_sec=0))
check("дневной лимит: сразу стоп, без перебора", not r["ok"] and calls == ["a:free"] and "дневной лимит" in r["reason"], (calls, r))
SCRIPT.clear()
SCRIPT.update({"a:free": [(200, {"error": {"message": "upstream", "code": 502}})] * 2,
               "b:free": [(404, {"error": {"message": "No endpoints found that support image input"}})],
               "c:free": [ok]})
calls.clear()
r = asyncio.run(vision.describe_image(img, "p.png", "", key="k", models=["a:free", "b:free", "c:free"], pause_sec=0))
check("ошибка внутри ответа 200 и 404 — следующая модель", r["ok"] and calls == ["a:free", "b:free", "c:free"], (calls, r))
SCRIPT.clear()
calls.clear()
r = asyncio.run(vision.describe_image(img, "p.png", "", key="", models=["a:free"]))
check("нет ключа — понятная причина, без запросов", not r["ok"] and not calls and "ключа" in r["reason"], r)
vision._save_description(img, "c:free", "Шкаф")
check("описание сохранено рядом с файлом", (vision.cached_description(img) or {}).get("text") == "Шкаф")
vision.httpx.AsyncClient = real_client

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)} из {len(results)} проверок прошли.")
sys.exit(1 if bad else 0)
