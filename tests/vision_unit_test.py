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

# ---------- приложение как «модель для картинок» Hermes (vision_analyze идёт через приложение)
PX = {"provider": "custom", "model": vision.PROXY_MODEL, "base_url": "http://127.0.0.1:3000/vision/v1", "api_key": "t" * 40}
px_new, _ = vision.set_vision_keys_text(base, PX)
pv = yaml.safe_load(px_new)["auxiliary"]["vision"]
check("прокси: ключи auxiliary.vision поставлены", all(pv[k] == v for k, v in PX.items()) and pv["timeout"] == 120, px_new)
check("прокси: комментарии, соседние блоки и пометка на месте",
      "# побочные задачи" in px_new and "# фото" in px_new and px_new.count(vision.PROXY_NOTE) == 1
      and vision._without_keys(yaml.safe_load(px_new)) == vision._without_keys(yaml.safe_load(base)), px_new)
px_again, _ = vision.set_vision_keys_text(px_new, PX)
check("прокси: повторный запуск ничего не меняет", px_again == px_new)
back, _ = vision.set_vision_keys_text(px_new, {"provider": "openrouter", "model": "nvidia/nemotron-3.5-super-vl:free",
                                                "base_url": None, "api_key": None})
check("прокси: возврат как было (тот же YAML, пометки нет)", yaml.safe_load(back) == yaml.safe_load(base)
      and vision.PROXY_NOTE not in back, back)
nv, _ = vision.set_vision_keys_text("model:\n  default: x\n", PX)
check("прокси: нет auxiliary — блок добавлен", (yaml.safe_load(nv).get("auxiliary") or {}).get("vision", {}).get("model") == vision.PROXY_MODEL
      and yaml.safe_load(nv)["model"]["default"] == "x", nv)
crlf, _ = vision.set_vision_keys_text(base.replace("\n", "\r\n"), PX)
check("прокси: CRLF Windows сохранён", "\r\n" in crlf and "\n" not in crlf.replace("\r\n", ""), repr(crlf[-80:]))

# ensure_proxy на настоящем файле: включение, запоминание прежней модели, выключение
pf = tmpfile(base, bom=True)
r1 = vision.ensure_proxy(pf, True)
vis1 = vision.read_vision_config(pf)
check("ensure_proxy: включил, config указывает на приложение", r1["proxy"] and vision.is_proxy_config(vis1)
      and vis1["provider"] == "custom" and vis1["base_url"] == vision.proxy_base_url(), (r1, vis1))
check("ensure_proxy: BOM сохранён, прежняя модель запомнена", pf.read_bytes().startswith(b"\xef\xbb\xbf")
      and vision.primary_model(vis1) == "nvidia/nemotron-3.5-super-vl:free", vision.load_state())
check("ensure_proxy: пароль приложения в config.yaml", vision.check_token("Bearer " + vis1["api_key"])
      and not vision.check_token("Bearer wrong") and not vision.check_token(""), vis1.get("api_key", "")[:10])
r2 = vision.ensure_proxy(pf, True)
check("ensure_proxy: второй раз без изменений", not r2.get("changed") and r2["proxy"], r2)
check("ensure_proxy: без ключа OpenRouter ничего не включает", not vision.ensure_proxy(tmpfile(base), False)["proxy"])
os.environ["VISION_PROXY"] = "false"
r3 = vision.ensure_proxy(pf, True)
os.environ.pop("VISION_PROXY")
check("VISION_PROXY=false: вернул прежнюю модель для картинок", yaml.safe_load(pf.read_bytes().decode("utf-8-sig")) == yaml.safe_load(base)
      and r3.get("changed"), (r3, pf.read_text(encoding="utf-8-sig")))

# сам ответ Hermes: перебор бесплатных моделей
from server import usage  # noqa: E402
usage.openrouter_key = lambda: ("k", "test")


async def _models(video):
    return ["a:free", "b:free", "paid/model"]
vision.proxy_models = _models
hermes_req = {"model": vision.PROXY_MODEL, "temperature": 0.1, "max_tokens": 900,
              "messages": [{"role": "user", "content": [{"type": "text", "text": "Опиши"},
                                                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}
SCRIPT.clear()
SCRIPT.update({"a:free": [(503, {"error": {"message": "content safety screening is temporarily unavailable"}})], "b:free": [ok]})
calls.clear()
st, out = asyncio.run(vision.proxy_chat(hermes_req))
check("прокси: NVIDIA 503 -> следующая бесплатная, ответ в формате OpenAI", st == 200 and out["choices"][0]["message"]["content"] == "Шкаф"
      and calls == ["a:free", "b:free"], (st, out, calls))
check("прокси: платная модель не пробовалась", "paid/model" not in calls, calls)
SCRIPT.clear()
SCRIPT.update({"a:free": [busy] * 3, "b:free": [busy] * 3})
calls.clear()
vision.call_free_models.__kwdefaults__  # noqa: B018
orig_cfm = vision.call_free_models


async def quick(*a, **k):
    k["pause_sec"] = 0
    return await orig_cfm(*a, **k)
vision.call_free_models = quick
st, out = asyncio.run(vision.proxy_chat(hermes_req))
check("прокси: все заняты (два круга) -> 503 с понятной причиной", st == 503 and "My Duet" in out["error"]["message"]
      and calls == ["a:free", "b:free", "a:free", "b:free"], (st, out, calls))
SCRIPT.clear()
SCRIPT.update({"a:free": [(429, {"error": {"message": "Rate limit exceeded: free-models-per-day"}})]})
calls.clear()
st, out = asyncio.run(vision.proxy_chat(hermes_req))
check("прокси: дневной лимит -> 429 сразу", st == 429 and calls == ["a:free"] and "дневной лимит" in out["error"]["message"], (st, out))
vision.call_free_models = orig_cfm
st, out = asyncio.run(vision.proxy_chat({"messages": []}))
check("прокси: пустой запрос -> 400", st == 400)
vision.httpx.AsyncClient = real_client

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)} из {len(results)} проверок прошли.")
sys.exit(1 if bad else 0)
