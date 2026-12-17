"""Study a reference (video, a picture, or a folder of screenshots) and write what is needed to make a video in its style.

Output folder out/analyze/<name>/:
  sheet_01.png ...  frames every N seconds with time stamps (LOOK at them)
  shots.png         every shot: start, middle, end
  strip_*.png       consecutive frames around the first transitions (how things move)
  report.md / .json numbers: size, length, shot lengths, cuts, transitions guess, motion, palette, tempo
  style.md          style card to fill in after looking at the pictures (prefilled where numbers can tell)
  draft.json        studio spec with the reference timing, colours and transitions; texts are placeholders
"""
import json
import os
import shutil
import subprocess

import numpy as np
from PIL import Image, ImageDraw

from .core import font_path
from PIL import ImageFont

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def _font(size):
    return ImageFont.truetype(font_path("mono-bold"), size)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate",
                          "-show_entries", "format=duration", "-of", "json", path], capture_output=True, text=True, check=True)
    j = json.loads(out.stdout)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    a, b = v["r_frame_rate"].split("/")
    return dict(w=int(v["width"]), h=int(v["height"]), fps=float(a) / max(float(b), 1), dur=float(j["format"]["duration"]),
                audio=any(s["codec_type"] == "audio" for s in j["streams"]))


def frames(path, fps, w, h, gray=False, start=None, dur=None):
    cmd = ["ffmpeg", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0, start):.3f}"]
    cmd += ["-i", path]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-vf", f"fps={fps},scale={w}:{h}" + (",format=gray" if gray else ""), "-f", "rawvideo",
            "-pix_fmt", "gray" if gray else "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    c = 1 if gray else 3
    n = len(raw) // (w * h * c)
    a = np.frombuffer(raw[: n * w * h * c], np.uint8)
    return a.reshape(n, h, w) if gray else a.reshape(n, h, w, 3)


def grab(path, t, w, h):
    """one exact frame at time t"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", path, "-frames:v", "1",
                          "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    if len(raw) < w * h * 3:
        return np.full((h, w, 3), 40, np.uint8)
    return np.frombuffer(raw[: w * h * 3], np.uint8).reshape(h, w, 3)


def label(im, text):
    d = ImageDraw.Draw(im)
    f = _font(15)
    d.rectangle((0, 0, f.getlength(text) + 12, 22), fill=(0, 0, 0))
    d.text((6, 2), text, font=f, fill=(255, 230, 0))
    return im


def tile(images, labels, cols, path, gap=4):
    w, h = images[0].shape[1], images[0].shape[0]
    rows = (len(images) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (w + gap) - gap, rows * (h + gap) - gap), (40, 40, 40))
    for k, (im, lb) in enumerate(zip(images, labels)):
        sheet.paste(label(Image.fromarray(np.ascontiguousarray(im)), lb), ((k % cols) * (w + gap), (k // cols) * (h + gap)))
    sheet.save(path)
    return path


def palette(rgb, n=6):
    px = rgb.reshape(-1, 3)
    if len(px) > 60000:
        px = px[:: len(px) // 60000]
    im = Image.fromarray(px.reshape(1, -1, 3).astype(np.uint8)).quantize(n, method=Image.Quantize.MEDIANCUT)
    pal = im.getpalette()[: n * 3]
    out, seen = [], []
    for cnt, idx in sorted(im.getcolors(), reverse=True):
        r, g, b = pal[idx * 3: idx * 3 + 3]
        near = next((k for k, c in enumerate(seen) if abs(c[0] - r) + abs(c[1] - g) + abs(c[2] - b) < 48), None)
        if near is not None:
            out[near]["share"] = round(out[near]["share"] + cnt / len(px), 3)
            continue
        seen.append((r, g, b))
        out.append(dict(hex=f"#{r:02X}{g:02X}{b:02X}", share=round(cnt / len(px), 3)))
    out.sort(key=lambda c: -c["share"])
    p = px.astype(int)
    mx, mn = p.max(1), p.min(1)
    sat = p[((mx - mn) / (mx + 1) > 0.55) & (mx > 120)]
    if len(sat) > len(p) * 0.002:
        r, g, b = np.median(sat, axis=0).astype(int)
        out.append(dict(hex=f"#{r:02X}{g:02X}{b:02X}", share=round(len(sat) / len(p), 4), accent=True))
    return out


def _lum(hexs):
    h = hexs.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.299 * r + 0.587 * g + 0.114 * b


def find_cuts(g, fps):
    """shot changes and how they happen (cut / fade / flash / gradual)"""
    ad = np.abs(np.diff(g.astype(np.int16), axis=0))
    d = ad.mean(axis=(1, 2)) / 255
    mean = g.reshape(len(g), -1).mean(1)
    if len(d) == 0:
        return [], d
    # share of pixels that changed a lot: catches cuts on plain backgrounds where only small text changes
    fr = (ad > 60).mean(axis=(1, 2))
    fmed = np.median(fr)
    fthr = max(0.008, fmed + 8 * (np.median(np.abs(fr - fmed)) + 1e-4), 4 * fmed)
    med = np.median(d)
    mad = np.median(np.abs(d - med)) + 1e-4
    thr = max(0.025, med + 7 * mad, 3 * med)
    # only a one-frame jump counts here (a cut); text zooming or sliding changes pixels over many frames
    prev = np.concatenate([[0], fr[:-1]])
    nxt = np.concatenate([fr[1:], [0]])
    jump = (fr > fthr) & (prev < fr * 0.4) & (nxt < fr * 0.4)
    d = np.where(jump, np.maximum(d, thr * 1.01), d)
    out, i = [], 0
    while i < len(d):
        if d[i] > thr:
            j = i
            while j + 1 < len(d) and d[j + 1] > thr * 0.5 and (j + 1 - i) / fps < 1.0:
                j += 1
            span = (j - i + 1) / fps
            lo, hi = mean[max(0, i - 1): j + 2].min(), mean[max(0, i - 1): j + 2].max()
            before, after = mean[max(0, i - 2)], mean[min(len(mean) - 1, j + 2)]
            if hi > 228 and hi - min(before, after) > 25:
                kind = "flash (white)"
            elif lo < 20 and min(before, after) - lo > 40:
                kind = "fade through black"
            elif span <= 1.5 / fps:
                kind = "hard cut"
            else:
                kind = "gradual (fade, slide, wipe or zoom: look at the strip)"
            t = (i + 1) / fps
            if t >= 0.3 and (not out or t - out[-1]["t"] >= 0.3):
                out.append(dict(t=round(t, 2), kind=kind, span=round(span, 2)))
            i = j + 1
        else:
            i += 1
    return out, d


def _is_media(path):
    return os.path.isdir(path) or path.lower().endswith(IMG_EXT)


def run(ref, every=0.5, name=None, out_root="out"):
    name = name or os.path.splitext(os.path.basename(ref.rstrip("/\\")))[0]
    od = os.path.join(out_root, "analyze", name)
    os.makedirs(od, exist_ok=True)
    if _is_media(ref):
        return _run_pictures(ref, od, name)
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg not found: install it (Windows: winget install Gyan.FFmpeg)")
    info = probe(ref)
    W, H = info["w"], info["h"]
    tw = 240
    th = int(round(tw * H / W / 2) * 2)
    rgb = frames(ref, 1 / every, tw, th)
    sheets, per = [], 18
    for k in range(0, len(rgb), per):
        part = rgb[k:k + per]
        sheets.append(os.path.basename(tile(list(part), [f"{(k + i) * every:.1f}s" for i in range(len(part))], 6,
                                            os.path.join(od, f"sheet_{k // per + 1:02d}.png"))))
    gf = 15
    gw = 160
    g = frames(ref, gf, gw, int(round(gw * H / W / 2) * 2), gray=True)
    cuts, diff = find_cuts(g, gf)
    bounds = [0.0] + [c["t"] for c in cuts] + [info["dur"]]
    shots = []
    sh_imgs, sh_lb = [], []
    for k in range(len(bounds) - 1):
        a, b = bounds[k], bounds[k + 1]
        i0, i1 = int(a * gf), max(int(a * gf) + 1, int(b * gf) - 1)
        mot = float(diff[i0:i1].mean()) if i1 > i0 and i0 < len(diff) else 0.0
        mid = grab(ref, (a + b) / 2, tw, th)
        pal = palette(mid, 4)
        shots.append(dict(n=k + 1, start=round(a, 2), end=round(b, 2), dur=round(b - a, 2),
                          motion=("still" if mot < 0.004 else "slow" if mot < 0.012 else "moving" if mot < 0.03 else "fast"),
                          motion_value=round(mot, 4), main_colours=[p["hex"] for p in pal[:3]],
                          bright=round(float(mid.mean()), 1),
                          into=(cuts[k - 1]["kind"] if k > 0 else "start")))
        if k < 12:
            for t, tag in ((a + 0.12, "start"), ((a + b) / 2, "mid"), (max(a + 0.12, b - 0.15), "end")):
                sh_imgs.append(grab(ref, t, tw, th))
                sh_lb.append(f"S{k + 1} {tag} {t:.1f}s")
    tile(sh_imgs, sh_lb, 6, os.path.join(od, "shots.png"))
    strips = []
    for c in cuts[:3]:
        s0 = max(0, c["t"] - 0.35)
        fr = frames(ref, min(30, info["fps"]), tw, th, start=s0, dur=0.8)
        if len(fr):
            strips.append(os.path.basename(tile(list(fr), [f"{s0 + i / min(30, info['fps']):.2f}s" for i in range(len(fr))], 8,
                                                os.path.join(od, f"strip_{c['t']:.2f}.png"))))
    allpal = palette(rgb[:: max(1, len(rgb) // 12)], 8)
    rep = dict(source=os.path.abspath(ref), kind="video", size=f"{W}x{H}", aspect=_aspect(W, H), duration=round(info["dur"], 2),
               fps=round(info["fps"], 2), shots=shots, cuts=cuts, palette=allpal, sheets=sheets, strips=strips,
               avg_shot=round(info["dur"] / max(1, len(shots)), 2))
    if info["audio"]:
        try:
            from . import music
            bpm, first = music.detect_tempo(ref, 0, min(40, info["dur"]))
            spb = 60 / bpm
            onb = [min(((c["t"] - first) / spb) % 1, 1 - ((c["t"] - first) / spb) % 1) < 0.25 for c in cuts]
            rep.update(bpm=round(float(bpm), 1), first_beat=round(float(first), 2), cuts_on_beat=f"{sum(onb)}/{len(cuts)}")
        except Exception as e:  # noqa: BLE001
            rep.update(bpm=None, audio_note=f"tempo not found: {e}")
    else:
        rep.update(bpm=None, audio_note="no sound track")
    _write(od, rep, name)
    return od


def _aspect(w, h):
    r = w / h
    for nm, v in (("9:16", 9 / 16), ("4:5", 0.8), ("1:1", 1.0), ("16:9", 16 / 9), ("3:4", 0.75)):
        if abs(r - v) < 0.03:
            return nm
    return f"{w}:{h}"


def _run_pictures(ref, od, name):
    files = [ref] if os.path.isfile(ref) else sorted(os.path.join(ref, f) for f in os.listdir(ref) if f.lower().endswith(IMG_EXT))
    if not files:
        raise SystemExit("no pictures found")
    ims = [Image.open(f).convert("RGB") for f in files]
    W, H = ims[0].size
    tw = 300
    th = int(round(tw * H / W / 2) * 2)
    small = [np.asarray(im.resize((tw, th))) for im in ims]
    tile(small, [os.path.basename(f)[:22] for f in files], 4, os.path.join(od, "sheet_01.png"))
    shots = []
    for k, s in enumerate(small):
        pal = palette(s, 4)
        shots.append(dict(n=k + 1, picture=os.path.basename(files[k]), main_colours=[p["hex"] for p in pal[:3]], bright=round(float(s.mean()), 1)))
    rep = dict(source=os.path.abspath(ref), kind="pictures", size=f"{W}x{H}", aspect=_aspect(W, H), shots=shots,
               palette=palette(np.stack(small), 8), sheets=["sheet_01.png"], bpm=None,
               note="Pictures show the look only. Timing, motion and transitions: ask for the video or decide them yourself.")
    _write(od, rep, name)
    return od


def _write(od, rep, name):
    json.dump(rep, open(os.path.join(od, "report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    L = [f"# Reference: {name}", "", f"- kind: {rep['kind']}, size {rep['size']} ({rep['aspect']})"]
    if rep["kind"] == "video":
        L += [f"- length {rep['duration']}s, {len(rep['shots'])} shots, average shot {rep['avg_shot']}s",
              f"- tempo: {rep.get('bpm') or '—'} bpm" + (f", cuts on beat {rep['cuts_on_beat']}" if rep.get("cuts_on_beat") else "") + (f" ({rep.get('audio_note')})" if rep.get("audio_note") else "")]
    L += ["- palette: " + ", ".join(p["hex"] + (" (accent)" if p.get("accent") else f" {int(p['share'] * 100)}%") for p in rep["palette"]), "", "## Shots", ""]
    for s in rep["shots"]:
        if rep["kind"] == "video":
            L.append(f"{s['n']}. {s['start']}–{s['end']}s ({s['dur']}s), comes in by {s['into']}, motion {s['motion']}, colours {' '.join(s['main_colours'])}")
        else:
            L.append(f"{s['n']}. {s['picture']}: colours {' '.join(s['main_colours'])}")
    L += ["", "Pictures to look at: " + ", ".join(rep["sheets"] + ["shots.png"] * (rep["kind"] == "video") + rep.get("strips", []))]
    open(os.path.join(od, "report.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    _style_card(od, rep, name)
    _draft(od, rep, name)


def _style_card(od, rep, name):
    pal = rep["palette"]
    bgc = max(pal[:3], key=lambda p: p["share"])["hex"]
    acc = next((p["hex"] for p in pal if p.get("accent")), pal[1]["hex"] if len(pal) > 1 else "#FFFFFF")
    pace = "—"
    if rep["kind"] == "video":
        a = rep["avg_shot"]
        pace = "very fast (cut < 0.8s)" if a < 0.8 else "fast" if a < 1.6 else "medium" if a < 3 else "slow, calm"
    kinds = sorted({c["kind"] for c in rep.get("cuts", [])})
    T = f"""# Style card: {name}

Fill every line marked ✎ after LOOKING at {', '.join(rep['sheets'])}{', shots.png and the strips' if rep['kind'] == 'video' else ''}.
Describe what you see, in your own words. Never copy the reference's logo, brand name, people or footage.

## Measured (from numbers)
- format: {rep['aspect']} ({rep['size']})
- length: {rep.get('duration', '—')}s, shots: {len(rep['shots'])}, pace: {pace}
- tempo: {rep.get('bpm') or '—'} bpm
- background colour guess: {bgc}; accent guess: {acc}; full palette: {' '.join(p['hex'] for p in pal)}
- transitions seen: {', '.join(kinds) or '—'}

## Look ✎
- background: (flat colour / gradient / photo / video / pattern / paper texture …) ✎
- type: (heavy sans / condensed / serif / mono / handwritten; UPPER or normal; size relative to width) ✎
- text placement: (centre / left column / top-bottom / captions at bottom …) ✎
- text boxes and highlights: (box behind words / marker / underline / outline / none) ✎
- graphic elements: (shapes, lines, stickers, frames, icons, progress bar …) ✎
- texture and grade: (grain / vignette / scanlines / warm or cool / high contrast) ✎

## Motion ✎
- how text appears: (word by word / letter by letter / typewriter / pop / slide / mask wipe / karaoke) ✎
- how things move while on screen: (still / slow zoom / float / shake on beat) ✎
- camera: (static / slow push-in / zoom punches on beat / handheld shake) ✎
- transitions between shots: (hard cut / flash / whip / slide / zoom / glitch) ✎
- rhythm: (cuts on beat? text in sync with music?) ✎

## Structure ✎
Shot by shot: what each shot does (hook, problem, proof, list, price, call to action …).

## Map to the studio
Pick from vs: text reveal = none|words|letters|lines|typewriter|scramble|karaoke; in/out = fade|rise|drop|pop|zoom-in|stamp|blur|slide-*|wipe-*|glitch|swing;
loops = float|pulse|wiggle|shake|beat|breathe; transitions = cut|fade|fade-black|flash|slide-*|whip-*|zoom|glitch|iris|wipe-*|blur|blinds;
effects = grain|vignette|scanlines|rgb_split|grade|letterbox|beat_zoom. Anything the list can't do: write a plugin (plugins/README.md).
"""
    open(os.path.join(od, "style.md"), "w", encoding="utf-8").write(T)


def _draft(od, rep, name):
    W, H = map(int, rep["size"].split("x"))
    asp = rep["aspect"]
    cw, ch = {"9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080), "16:9": (1920, 1080), "3:4": (1080, 1440)}.get(asp, (1080, int(1080 * H / W) // 2 * 2))
    pal = rep["palette"]
    acc = next((p["hex"] for p in pal if p.get("accent")), "#FFD400")
    trmap = {"hard cut": "cut", "flash (white)": "flash", "fade through black": "fade-black"}
    scenes = []
    for k, s in enumerate(rep["shots"][:12]):
        bgc = s["main_colours"][0]
        ink = "#111111" if _lum(bgc) > 140 else "#FFFFFF"
        sc = {"id": f"shot{k + 1}", "dur": s.get("dur", 2.0), "bg": {"type": "color", "color": bgc},
              "layers": [{"type": "text", "text": f"TEXT {k + 1}", "font": "bold", "size": 110, "color": ink,
                          "x": "50%", "y": "50%", "max_w": "84%", "in": {"fx": "rise", "dur": 0.4}, "reveal": "words"}]}
        if k > 0:
            kind = s.get("into", "hard cut")
            sc["transition"] = {"type": trmap.get(kind, "fade"), "dur": 0 if kind == "hard cut" else 0.3}
        scenes.append(sc)
    d = {"meta": {"from_reference": name, "note": "Timing, colours and transitions come from the reference. Replace texts, fonts, motion and layers after reading style.md."},
         "canvas": {"w": cw, "h": ch, "fps": 30},
         "vars": {"bg": pal[0]["hex"], "ink": "#111111" if _lum(pal[0]["hex"]) > 140 else "#FFFFFF", "accent": acc},
         "scenes": scenes}
    if rep.get("bpm"):
        d["bpm"] = rep["bpm"]
    json.dump(d, open(os.path.join(od, "draft.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def compare(ref_dir, video, n=6, out=None):
    """side by side: reference (left) vs ours (right) at the same relative moments"""
    rep = json.load(open(os.path.join(ref_dir, "report.json"), encoding="utf-8"))
    mine = probe(video)
    tw = 240
    pairs, labels = [], []
    if rep["kind"] == "video":
        rinfo = probe(rep["source"])
        th = int(round(tw * mine["h"] / mine["w"] / 2) * 2)
        rth = int(round(tw * rinfo["h"] / rinfo["w"] / 2) * 2)
        for k in range(n):
            rel = (k + 0.5) / n
            a = frames(rep["source"], 1, tw, rth, start=rel * rinfo["dur"], dur=0.5)
            b = frames(video, 1, tw, th, start=rel * mine["dur"], dur=0.5)
            if len(a) and len(b):
                pairs += [_pad(a[0], max(th, rth)), _pad(b[0], max(th, rth))]
                labels += [f"REF {rel * rinfo['dur']:.1f}s", f"OURS {rel * mine['dur']:.1f}s"]
    else:
        th = int(round(tw * mine["h"] / mine["w"] / 2) * 2)
        src = rep["source"]
        files = [src] if os.path.isfile(src) else sorted(os.path.join(src, f) for f in os.listdir(src) if f.lower().endswith(IMG_EXT))
        for k, f in enumerate(files[:n]):
            im = Image.open(f).convert("RGB")
            rh = int(round(tw * im.height / im.width / 2) * 2)
            rel = (k + 0.5) / max(1, min(n, len(files)))
            b = frames(video, 1, tw, th, start=rel * mine["dur"], dur=0.5)
            if len(b):
                hh = max(th, rh)
                pairs += [_pad(np.asarray(im.resize((tw, rh))), hh), _pad(b[0], hh)]
                labels += [f"REF {os.path.basename(f)[:14]}", f"OURS {rel * mine['dur']:.1f}s"]
    out = out or os.path.join(ref_dir, "compare.png")
    tile(pairs, labels, 6, out)
    return out


def _pad(a, h):
    if a.shape[0] == h:
        return a
    p = np.full((h, a.shape[1], 3), 40, np.uint8)
    p[: a.shape[0]] = a
    return p
