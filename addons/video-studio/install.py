"""Ставит движок video-studio и новые видео-навыки в набор агентов my-duet.

Запуск из папки приложения:  .venv\\Scripts\\python addons\\video-studio\\install.py
(или просто install-video-studio.bat). Можно запускать повторно: уже сделанное пропускается.

Что делает:
1. Находит папку набора агентов так же, как приложение (MYDUET_DIR из .env или ../my-duet).
2. Кладёт копию файлов, которые поменяет, в my-duet/.history/video-studio-<время>/.
3. Копирует движок в my-duet/extras/video-studio/ (ваши reels/, out/, assets/ и music/ не трогает).
4. Ставит навыки video-maker и video-watch, агентов 05 и 06.
5. Правит маршрутизацию в агентах 00, 01, 07, 09, описание навыка motion-reel и README набора.
6. Пересобирает registry.json и FULL-PROMPT.md.
7. Проверяет Python с Pillow и numpy и ffmpeg, которыми будет пользоваться агент.
"""
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parents[1]
sys.path.insert(0, str(APP_DIR))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from server import config  # noqa: E402  (читает .env приложения)

ROOT = config.MYDUET_DIR
log = []


def say(ok, text):
    mark = "OK " if ok is True else ("-- " if ok is None else "!! ")
    print(mark + text)
    log.append((ok, text))


def read(p):
    return p.read_text(encoding="utf-8-sig")


def write(p, s):
    p.write_text(s, encoding="utf-8", newline="\n")


def header_end(s):
    return s.index("\n---", 4) if s.startswith("---") else 0


def add_skills(s, names):
    """Добавляет навыки в список metadata.skills в шапке агента."""
    h = header_end(s)
    head = s[:h]
    if "  skills:\n" not in head:
        return s, False
    changed = False
    for n in reversed(names):
        if not re.search(rf"^  - {re.escape(n)}\s*$", head, re.M):
            head = head.replace("  skills:\n", f"  skills:\n  - {n}\n", 1)
            changed = True
    return head + s[h:], changed


def replace_line(s, prefix, new):
    """Меняет строку, которая начинается с prefix."""
    lines = s.split("\n")
    for i, ln in enumerate(lines):
        if ln.startswith(prefix):
            if ln == new:
                return s, None
            lines[i] = new
            return "\n".join(lines), True
    return s, False


def replace_section(s, heading, body):
    """Меняет раздел от строки heading до следующего заголовка того же уровня; нет раздела — дописывает в конец."""
    level = heading.split(" ")[0] + " "
    lines = s.split("\n")
    start = next((i for i, ln in enumerate(lines) if ln.strip() == heading), None)
    new = [heading, ""] + body.strip("\n").split("\n") + [""]
    if start is None:
        return s.rstrip("\n") + "\n\n" + "\n".join(new) + "\n", True
    end = next((j for j in range(start + 1, len(lines)) if lines[j].startswith(level)), len(lines))
    if lines[start:end] == new:
        return s, None
    return "\n".join(lines[:start] + new + lines[end:]), True


# ------------------------------------------------------------------ тексты правок
ROW_05 = ("| 05 | reel-analyst |", "| 05 | reel-analyst | Прислал видео, скриншоты или картинку-референс: «разбери», «сделай похоже», «в таком стиле» | Путь к файлу или папке, тема его ролика, язык, факты | Паспорт стиля `style.md` + файл `reels/<имя>.json` для video-studio, лист кадров и сравнение с референсом |")
ROW_06 = ("| 06 | reel-scenarist |", "| 06 | reel-scenarist | Нужен рилс или ролик из темы, текста или его фото/клипов без референса | Тема, язык, цифры и факты от него, длина, формат, его файлы | `reels/<имя>.json` в подходящем стиле из библиотеки video-studio (или `scenes/<имя>.json`, если просил стиль с точкой) + 2–3 варианта хука |")
VIDEO_ATTACH = ("- Пришло **видео**", "- Пришло **видео** (mp4, mov, webm), скриншоты чужого ролика или ссылка на рилс/Shorts: всегда разбирай по скилу `video-watch` (`studio.py analyze` + ffmpeg: планы, склейки, темп, цвета, кадры). Ему не нужно писать «через video-watch». По ссылке попроси сам файл или скриншоты. Если ffmpeg или Python не найдены, скажи об этом одной строкой и разбери хотя бы по кадрам через vision.")
REELS_SECTION = """Если просят рилс, Reels/Shorts, ролик, промо, монтаж или «сделай как в этом видео»:
- Работай по скилу `video-maker` (движок `extras/video-studio/`): любой стиль из одного файла JSON. Референс сначала разбирай по `video-watch`. Стиль с точкой (`motion-reel`) — только если он прямо его просит.
- **Не повторяй прошлый ролик с новыми цветами и текстами.** Новый референс — новый стиль: другая композиция, шрифт, анимация, переходы. Без референса выбирай стиль из библиотеки (`python studio.py styles`) по задаче и не бери тот же, что в прошлый раз, если он не просил.
- Если есть отдельные агенты, отдай разбор референса `reel-analyst`, ролик из темы — `reel-scenarist`. Если их нет, делай сам по тем же скилам.
- Перед тем как отдать ролик, посмотри лист кадров (`--sheet`) и, если был референс, `compare.png`.
- Нужны ИИ-клипы (люди, места, 3D, которых у него нет) — предложи, назови цену, делай только после его «да».
- Цифры и обещания в ролике — только от него. Чужие фразы, бренды, людей, кадры и музыку не копируй. Публикует он сам."""

H_ROWS = [
    ("| «Разбери этот рилс»", "| «Разбери этот рилс», «сделай как в этом видео», «в таком стиле» (видео, скриншоты, картинка) | 05 Аналитик рилсов | video-watch, video-maker | Путь к файлу или папке, тема, язык, факты | Паспорт стиля, `reels/<имя>.json`, лист кадров, сравнение с референсом, MP4, что не повторено |"),
    ("| «Сделай рилс", "| «Сделай рилс/ролик про …», «смонтируй из моих фото» | 06 Сценарист рилсов | video-maker, motion-reel (только стиль с точкой), youtube-competitors | Тема, аудитория, язык, формат, факты, действие в конце, его файлы | `reels/<имя>.json` в стиле из библиотеки, MP4 + список цифр на проверку |"),
]

DESIGNER_BLOCK = """**Если ролик сделан в video-studio** (файл `reels/<имя>.json`, а не `scenes/`), статика берётся из того же стиля:
- обложка: `python studio.py render reels/<имя>.json --stills <секунда>` — кадр, где хук виден целиком; при нужде добавь в файл сцену-обложку и отрендерь её кадр;
- карусель: скопируй файл в `reels/<имя>_carousel.json`, поставь `"canvas": {"w": 1080, "h": 1350}`, по сцене на слайд, и сними `--stills` в конце каждой сцены;
- превью YouTube: то же с `"canvas": {"w": 1280, "h": 720}`.
Посмотри каждую картинку сам. Стиль точки и `stills.py` — только для роликов motion-reel.

"""

DIRECTOR_LINE = "- **Брифы на видео:** для каждого ролика укажи референс (05) или стиль из библиотеки video-studio (06) под задачу ролика. Разные ролики плана — разные стили, если это не намеренная серия."

MOTION_DESC = "description: Делает моушн-рилсы 1080×1920 в одном фирменном стиле — одна цветная точка пишет текст, летит дугами между строками и заливает нули как жидкость. Используй ТОЛЬКО когда человек прямо просит этот стиль («с точкой», «как наш моушн-рилс»). Для любого другого видео, референса или монтажа — навык video-maker."
MOTION_REF = ("Если человек прислал видео-референс", "Это один стиль из многих. Если человек прислал референс в другом стиле или не просил точку, работай через навык `video-maker` (движок video-studio), а не здесь. Если референс именно в стиле точки, разбери его `python watch.py <видео>` из папки motion-reel и возвращайся сюда с шага 2.")

README_SECTION = """Главный движок — `extras/video-studio/`: Python 3, `pip install -r requirements.txt` (Pillow, numpy) и ffmpeg. Каждое видео — один файл JSON: фон, слои, анимация, переходы, камера, эффекты, музыка. Подробности в `extras/video-studio/README.md`.
- `python studio.py styles` — 7 готовых стилей; `new <стиль> <имя>` — копия под новый ролик.
- `python studio.py analyze <видео | картинка | папка скриншотов>` — разбор референса: планы, склейки, темп, цвета, кадры, паспорт стиля и черновик файла.
- `check` → `render --sheet` (лист кадров) → `render` (MP4) → `compare` (рядом с референсом).
- **Hermes:** папки `skills/video-maker`, `skills/video-watch`, `skills/motion-reel` в `~/.hermes/skills/` (в приложении: Админка → «Отправить навыки в Hermes»), движок остаётся в `extras/`.
- **Модель:** бесплатная модель справляется с готовыми стилями (меняет тексты, цвета, фото); новые стили по референсу и плагины лучше делает Claude Sonnet/Opus. Для разбора референса нужна модель, которая видит картинки.
- **Стиль с точкой** — `extras/motion-reel/` (render.py, watch.py, stills.py), только когда нужен именно он."""


# ------------------------------------------------------------------ шаги
def backup(stamp):
    dest = ROOT / ".history" / f"video-studio-{stamp}"
    items = ["agents/00-HIERARCHY.md", "agents/01-main-assistant.md", "agents/05-reel-analyst.md",
             "agents/06-reel-scenarist.md", "agents/07-visual-designer.md", "agents/09-marketing-director.md",
             "skills/motion-reel", "skills/video-watch", "skills/video-maker", "README.md", "registry.json",
             "registry.yaml", "FULL-PROMPT.md"]
    n = 0
    for rel in items:
        src = ROOT / rel
        if not src.exists():
            continue
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        n += 1
    say(True, f"Копия {n} файлов и папок до изменений: {dest}")


def copy_engine():
    src, dst = HERE / "engine", ROOT / "extras" / "video-studio"
    keep = {"reels", "out", "music"}  # работа пользователя: не перезаписываем
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dst / item.name
        if item.is_dir():
            if item.name in keep and target.exists():
                continue
            if item.name == "assets":
                shutil.copytree(item, target, dirs_exist_ok=True)  # добавляет примеры, свои файлы остаются
                continue
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(item, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(item, target)
    say(True, f"Движок: {dst}")


def copy_set():
    for d in (HERE / "set" / "skills").iterdir():
        t = ROOT / "skills" / d.name
        t.mkdir(parents=True, exist_ok=True)
        for f in d.iterdir():
            shutil.copy2(f, t / f.name)
        say(True, f"Навык {d.name}")
    for f in (HERE / "set" / "agents").iterdir():
        shutil.copy2(f, ROOT / "agents" / f.name)
        say(True, f"Агент {f.name}")


def patch(rel, fn):
    p = ROOT / rel
    if not p.exists():
        say(None, f"{rel}: нет файла, пропускаю")
        return
    s = read(p)
    new, notes = fn(s)
    if new != s:
        write(p, new)
    for ok, text in notes:
        say(ok, f"{rel}: {text}")


def p_main(s):
    notes = []
    s, ch = add_skills(s, ["video-watch", "video-maker"])
    notes.append((True if ch else None, "навыки video-maker, video-watch в шапке" + ("" if ch else " (уже были)")))
    for prefix, new in (ROW_05, ROW_06, VIDEO_ATTACH):
        s, ch = replace_line(s, prefix, new)
        notes.append((True if ch else (None if ch is None else False),
                      f"строка «{prefix.strip('|- ').strip()}»" + ("" if ch else (" (уже новая)" if ch is None else " не найдена"))))
    s, ch = replace_section(s, "## Рилсы и видео", REELS_SECTION)
    notes.append((True if ch else None, "раздел «Рилсы и видео»" + ("" if ch else " (уже новый)")))
    return s, notes


def p_hierarchy(s):
    notes = []
    for prefix, new in H_ROWS:
        s, ch = replace_line(s, prefix, new)
        notes.append((True if ch else (None if ch is None else False), f"строка {prefix}…" + ("" if ch else " (уже новая)" if ch is None else " не найдена")))
    lines = s.split("\n")
    for i, ln in enumerate(lines):
        if ln.startswith("| Карусель, обложка рилса") and "video-maker" not in ln:
            lines[i] = ln.replace("| 07 Дизайнер | ", "| 07 Дизайнер | video-maker, ", 1)
            notes.append((True, "дизайнеру добавлен video-maker"))
        if ln.startswith("**Цепочка для контента**") and "video-studio" not in ln:
            lines[i] = ln.replace("06 Сценарист → рендер по motion-reel →",
                                  "05 (если есть референс) или 06 → рендер в video-studio (motion-reel — только стиль с точкой) →", 1)
            notes.append((True, "цепочка для контента"))
        lines[i] = lines[i].replace("05 Аналитик рилсов (референс)", "05 Аналитик рилсов (референс → стиль)")
        lines[i] = lines[i].replace("06 Сценарист рилсов (JSON сцен)", "06 Сценарист рилсов (ролик в стиле из библиотеки)")
    return "\n".join(lines), notes


def p_designer(s):
    notes = []
    s, ch = add_skills(s, ["video-maker"])
    notes.append((True if ch else None, "навык video-maker" + ("" if ch else " (уже был)")))
    s = s.replace("ты переносишь стиль ролика в статику.\n", "ты переносишь стиль ролика в статику. Для роликов video-studio стиль берётся из их файла (см. ниже).\n", 1)
    if "Если ролик сделан в video-studio" in s:
        notes.append((None, "блок про video-studio уже есть"))
    elif "Для страницы или дашборда" in s:
        s = s.replace("Для страницы или дашборда", DESIGNER_BLOCK + "Для страницы или дашборда", 1)
        notes.append((True, "блок про обложки и карусель из video-studio"))
    else:
        s = s.rstrip("\n") + "\n\n" + DESIGNER_BLOCK
        notes.append((True, "блок про video-studio дописан в конец"))
    return s, notes


def p_director(s):
    if "Брифы на видео" in s:
        return s, [(None, "строка про брифы на видео уже есть")]
    lines = s.split("\n")
    for i, ln in enumerate(lines):
        if "06 сценарист" in ln and "07 дизайнер" in ln:
            lines.insert(i + 1, DIRECTOR_LINE)
            return "\n".join(lines), [(True, "строка про брифы на видео")]
    return s.rstrip("\n") + "\n\n" + DIRECTOR_LINE + "\n", [(True, "строка про брифы на видео дописана в конец")]


def p_motion(s):
    notes = []
    s, ch = replace_line(s, "description:", MOTION_DESC)
    notes.append((True if ch else None, "описание: только стиль с точкой"))
    s, ch = replace_line(s, MOTION_REF[0], MOTION_REF[1])
    notes.append((True if ch else None, "отсылка к video-maker" + ("" if ch else " (уже есть или нет абзаца)")))
    return s, notes


def p_readme(s):
    notes = []
    s = s.replace("├── extras/motion-reel/ ← движок: render.py (ролик), watch.py (разбор), stills.py (карусель и обложки)",
                  "├── extras/video-studio/ ← движок видео в любом стиле: studio.py (стили, разбор референса, проверка, рендер, сравнение)\n"
                  "├── extras/motion-reel/ ← стиль «точка пишет текст»: render.py, watch.py, stills.py (карусель и обложки)")
    s = s.replace("моушн-рилс с точкой (`motion-reel`), разбор видео-референса (`video-watch`),",
                  "видео в любом стиле по референсу, из библиотеки стилей или из твоих фото (`video-maker`), разбор видео-референса и скриншотов (`video-watch`), моушн-рилс с точкой (`motion-reel`),")
    n = sum(1 for d in (ROOT / "skills").iterdir() if (d / "SKILL.md").exists())
    s = re.sub(r"(skills/ +← )\d+ навык\w* в формате SKILL\.md", rf"\g<1>{n} навыков в формате SKILL.md", s)
    head, old = "### Видео (video-maker, video-watch, motion-reel)", "### Рилсы (motion-reel и video-watch)"
    if head not in s and old in s:
        s = s.replace(old, head + "\n\n" + README_SECTION + "\n\n" + "### Стиль с точкой (motion-reel)", 1)
        notes.append((True, "раздел «Видео»"))
        return s, notes
    s, ch = replace_section(s, head, README_SECTION)
    notes.append((True if ch else None, "раздел «Видео»"))
    return s, notes


def rebuild():
    script = ROOT / "extras" / "registry" / "build_registry.py"
    if script.exists():
        r = subprocess.run([sys.executable, str(script)], cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        last = (r.stdout.strip().splitlines() or [""])[0] if r.returncode == 0 else (r.stdout + r.stderr).strip()[-400:]
        say(r.returncode == 0, f"Реестр: {last}")
    else:
        say(None, "нет extras/registry/build_registry.py, реестр не пересобран")
    files = ["agents/01-main-assistant.md", "agents/00-HIERARCHY.md"] + [
        f"core/{n}" for n in ("01-PERSONA.md", "02-COMMUNICATION.md", "03-JUDGMENT.md", "04-ABOUT-JAVID.md",
                              "05-MEMORY.md", "06-DESIGN.md", "07-CODING.md")]
    if not (ROOT / "FULL-PROMPT.md").exists():
        return
    out = ["# FULL-PROMPT — всё в одном файле", "",
           "> Собрано из agents/01-main-assistant.md, agents/00-HIERARCHY.md и core/01–07. Не правь этот файл руками: правь core/ и запусти bash build.sh."]
    for rel in files:
        p = ROOT / rel
        if not p.exists():
            continue
        s = read(p)
        h = header_end(s)
        body = s[h + 4:] if h else s
        out += ["", "---", "", body.lstrip("\n").rstrip("\n")]
    write(ROOT / "FULL-PROMPT.md", "\n".join(out) + "\n")
    say(True, "FULL-PROMPT.md пересобран")


def check_tools():
    """Агент запускает studio.py обычным python из PATH: у него должны быть Pillow и numpy."""
    py = None
    for cand in (["py", "-3"], ["python"], ["python3"]):
        if shutil.which(cand[0]):
            py = cand
            break
    if not py:
        say(False, "Не нашёл python в PATH: агент не сможет запускать studio.py")
    else:
        r = subprocess.run(py + ["-c", "import PIL, numpy; print('ok')"], capture_output=True, text=True)
        if r.returncode == 0:
            say(True, f"{' '.join(py)}: Pillow и numpy есть")
        else:
            say(False, f"{' '.join(py)}: нет Pillow или numpy. Поставь: {' '.join(py)} -m pip install pillow numpy")
    for tool in ("ffmpeg", "ffprobe"):
        say(True if shutil.which(tool) else False, f"{tool}: " + ("есть" if shutil.which(tool) else "не найден, поставь: winget install Gyan.FFmpeg"))
    return py


def smoke(py):
    if not py:
        return
    studio = ROOT / "extras" / "video-studio" / "studio.py"
    r = subprocess.run(py + [str(studio), "check", str(studio.parent / "styles" / "product-promo.json")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    say(r.returncode == 0, "Проверка стиля product-promo: " + ((r.stdout.strip().splitlines() or ["?"])[-1] if r.returncode == 0 else (r.stdout + r.stderr).strip()[-300:]))
    if r.returncode != 0 or not shutil.which("ffmpeg"):
        return
    r = subprocess.run(py + [str(studio), "render", str(studio.parent / "styles" / "product-promo.json"), "--stills", "2"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    say(r.returncode == 0, "Пробный кадр: " + (str(studio.parent / "out" / "product-promo_2.00s.png") if r.returncode == 0 else (r.stdout + r.stderr).strip()[-300:]))


def main():
    if not (ROOT / "registry.json").is_file():
        print(f"Не нашёл набор агентов: {ROOT}. Впиши папку my-duet в MYDUET_DIR в .env приложения и запусти снова.")
        sys.exit(1)
    print(f"Набор агентов: {ROOT}\n")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup(stamp)
    copy_engine()
    copy_set()
    patch("agents/01-main-assistant.md", p_main)
    patch("agents/00-HIERARCHY.md", p_hierarchy)
    patch("agents/07-visual-designer.md", p_designer)
    patch("agents/09-marketing-director.md", p_director)
    patch("skills/motion-reel/SKILL.md", p_motion)
    patch("README.md", p_readme)
    rebuild()
    py = check_tools()
    smoke(py)
    bad = [t for ok, t in log if ok is False]
    print("\nГотово." if not bad else f"\nГотово, но есть {len(bad)} пункт(а) с «!!» выше: их нужно поправить.")
    if config.HERMES_SKILLS_DIR:
        print("Если Hermes читает навыки из своей папки: Админка → «Отправить навыки в Hermes».")


if __name__ == "__main__":
    main()
