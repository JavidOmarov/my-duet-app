"""Read a reel file (JSON) and check it before rendering. Errors say what is wrong and how to fix it,
so a weaker model can repair the file by itself."""
import difflib
import json
import os
import re

from . import core
from .core import IN_OUT_FX, LOOP_FX, color, parse_len, parse_time
from .render import TRANSITIONS
from .text import REVEALS

TOP = {"meta", "canvas", "vars", "fonts", "bpm", "audio", "effects", "scenes", "notes"}
CANVAS = {"w", "h", "fps", "lang", "margin", "safe"}
SCENE = {"id", "dur", "bg", "transition", "camera", "layers", "notes"}
BG = {"type", "color", "colors", "angle", "spin", "center", "flow", "src", "fit", "kenburns", "focus", "start", "speed",
      "kind", "size", "move", "line", "bg", "overlay", "layers_pattern", "a", "b", "dir", "at", "ease", "line_w"}
COMMON = {"type", "id", "at", "until", "x", "y", "anchor", "scale", "rotate", "opacity", "blur", "in", "out", "loop", "keys",
          "notes", "progress"}
LAYER = {
    "text": {"text", "font", "size", "color", "hl_color", "hl_style", "hl_text", "dim_color", "align", "line_h", "tracking",
             "max_w", "max_lines", "stroke", "box", "shadow", "reveal", "stagger", "unit_dur", "unit_fx", "case", "count",
             "cursor", "word_dur"},
    "image": {"src", "w", "h", "fit", "radius", "border", "shadow", "kenburns"},
    "video": {"src", "w", "h", "fit", "radius", "border", "shadow", "start", "speed"},
    "shape": {"shape", "w", "h", "r", "radius", "fill", "color", "stroke", "track", "width", "x2", "y2", "length", "angle", "points"},
    "group": {"layers"},
    "custom": {"plugin", "params"},
}
FX_KEYS = {"fx", "dur", "ease", "dist", "fade", "amp", "speed", "v", "low"}
TR_KEYS = {"type", "dur", "ease", "color", "x", "y", "edge", "edge_w", "count"}
EFFECTS = {"grain", "vignette", "scanlines", "rgb_split", "grade", "letterbox", "frame", "beat_zoom"}
AUDIO = {"file", "offset", "volume", "fade_in", "fade_out", "generate"}
CAMERA = {"zoom", "rotate", "pan", "shake", "ease", "beat_zoom"}


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        txt = f.read()
    try:
        return json.loads(txt)
    except json.JSONDecodeError as e:
        line = txt.splitlines()[e.lineno - 1] if e.lineno - 1 < len(txt.splitlines()) else ""
        hint = ""
        if "Expecting ',' delimiter" in e.msg:
            hint = " (a comma is missing between two items)"
        elif "Expecting property name" in e.msg:
            hint = " (remove the comma before } or ], or quote the key)"
        raise SystemExit(f"JSON error in {path} line {e.lineno}: {e.msg}{hint}\n  {line.strip()}")


class Report:
    def __init__(self):
        self.errors, self.warnings = [], []

    def err(self, where, msg):
        self.errors.append(f"{where}: {msg}")

    def warn(self, where, msg):
        self.warnings.append(f"{where}: {msg}")


def _keys(obj, allowed, where, rep):
    if not isinstance(obj, dict):
        rep.err(where, f"must be an object {{...}}, got {type(obj).__name__}")
        return
    for k in obj:
        if k.startswith("_"):
            continue
        if k not in allowed:
            near = difflib.get_close_matches(k, sorted(allowed), 1, 0.6)
            rep.err(where, f"unknown key \"{k}\"" + (f", did you mean \"{near[0]}\"?" if near else f"; allowed: {', '.join(sorted(allowed))}"))


def _choice(v, allowed, where, rep, what):
    if v not in allowed:
        near = difflib.get_close_matches(str(v), allowed, 1, 0.5)
        rep.err(where, f"unknown {what} \"{v}\"" + (f", did you mean \"{near[0]}\"?" if near else f"; use one of: {', '.join(allowed)}"))


def _eases(node, where, rep):
    """every "ease" anywhere in the file must be a known curve"""
    allowed = list(core.EASE) + list(core.EASE_ALIASES)
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "ease" and isinstance(v, str):
                _choice(v, allowed, (where or "top") + ".ease", rep, "ease")
            elif k != "meta":
                _eases(v, f"{where}.{k}" if where else k, rep)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _eases(v, f"{where}[{i}]", rep)


def _color(v, vars_, where, rep):
    if isinstance(v, dict):
        for c in v.get("colors", []):
            _color(c[0] if isinstance(c, list) and len(c) == 2 and isinstance(c[1], (int, float)) else c, vars_, where, rep)
        return
    try:
        color(v, vars_)
    except ValueError as e:
        rep.err(where, str(e))


def _time(v, dur, bpm, where, rep):
    try:
        return parse_time(v, dur, bpm)
    except (ValueError, TypeError) as e:
        rep.err(where, f"bad time {v!r}: {e}")
        return None


def _file(p, base, where, rep):
    q = p if os.path.isabs(p) else os.path.join(base, p)
    if not os.path.exists(q) and not os.path.exists(os.path.join(core.ROOT, p)):
        rep.err(where, f"file not found: {p} (paths are relative to the reel file or the studio folder)")


def check(spec, base_dir):
    rep = Report()
    if not isinstance(spec, dict):
        rep.err("file", "the top must be an object {...}")
        return rep
    _keys(spec, TOP, "top", rep)
    _eases(spec, "", rep)
    cv = spec.get("canvas", {})
    _keys(cv, CANVAS, "canvas", rep)
    W, H = int(cv.get("w", 1080)), int(cv.get("h", 1920))
    vars_ = spec.get("vars", {})
    set_font_map(spec.get("fonts"))
    for k, v in vars_.items():
        _color(v, vars_, f"vars.{k}", rep)
    for k, v in spec.get("fonts", {}).items():
        try:
            core.font_path(v)
        except ValueError as e:
            rep.err(f"fonts.{k}", str(e))
    bpm = spec.get("bpm")
    if "audio" in spec and spec["audio"]:
        _keys(spec["audio"], AUDIO, "audio", rep)
        if spec["audio"].get("file"):
            _file(spec["audio"]["file"], base_dir, "audio.file", rep)
    _keys(spec.get("effects", {}), EFFECTS, "effects", rep)
    scenes = spec.get("scenes")
    if not scenes or not isinstance(scenes, list):
        rep.err("scenes", "need a list with at least one scene")
        return rep
    total = 0
    trs = []
    for i, sc in enumerate(scenes):
        w = f"scene {i + 1}" + (f" ({sc.get('id')})" if isinstance(sc, dict) and sc.get("id") else "")
        _keys(sc, SCENE, w, rep)
        if not isinstance(sc, dict):
            continue
        d = _time(sc.get("dur", 3), None, bpm, w + ".dur", rep) or 3
        total += d
        if d < 0.3:
            rep.warn(w, f"only {d:.2f}s long")
        bg = sc.get("bg")
        if isinstance(bg, dict):
            _keys(bg, BG, w + ".bg", rep)
            _choice(bg.get("type", "color"), ["color", "gradient", "radial", "image", "video", "pattern", "split"], w + ".bg.type", rep, "background")
            if bg.get("src"):
                _file(bg["src"], base_dir, w + ".bg.src", rep)
            for k in ("color", "overlay"):
                if k in bg and not isinstance(bg[k], dict):
                    _color(bg[k], vars_, f"{w}.bg.{k}", rep)
            for c in bg.get("colors", []):
                _color(c, vars_, w + ".bg.colors", rep)
        elif bg is not None:
            _color(bg, vars_, w + ".bg", rep)
        tr = sc.get("transition")
        if tr:
            t = tr if isinstance(tr, dict) else {"type": tr}
            _keys(t, TR_KEYS, w + ".transition", rep)
            _choice(t.get("type", "cut"), TRANSITIONS, w + ".transition", rep, "transition")
            trs.append(t.get("type"))
        if sc.get("camera"):
            _keys(sc["camera"], CAMERA, w + ".camera", rep)
        layers = sc.get("layers", [])
        if not isinstance(layers, list):
            rep.err(w + ".layers", "must be a list [...]")
            continue
        for j, L in enumerate(layers):
            _layer(L, f"{w} layer {j + 1}", d, bpm, vars_, base_dir, W, H, cv, rep)
    if total > 90:
        rep.warn("scenes", f"the reel is {total:.1f}s long; Reels/Shorts work best at 7-45s")
    if len(trs) >= 4 and len(set(trs)) == 1:
        rep.warn("scenes", f"every transition is \"{trs[0]}\": fine if the reference does that, otherwise vary them")
    rep.total = total
    return rep


def _layer(L, w, d, bpm, vars_, base, W, H, cv, rep):
    if not isinstance(L, dict):
        rep.err(w, "a layer must be an object {...}")
        return
    kind = L.get("type", "text")
    if kind not in LAYER:
        _choice(kind, list(LAYER), w + ".type", rep, "layer type")
        return
    w = f"{w} [{kind}" + (f" {L['id']}" if L.get("id") else (f" '{str(L.get('text'))[:18]}'" if kind == "text" else "")) + "]"
    _keys(L, COMMON | LAYER[kind], w, rep)
    at = _time(L.get("at", 0), d, bpm, w + ".at", rep)
    until = _time(L.get("until", d), d, bpm, w + ".until", rep)
    if at is not None and until is not None:
        if at >= d:
            rep.err(w, f"starts at {at:.2f}s but the scene is only {d:.2f}s long")
        if until <= at:
            rep.err(w, f"\"until\" ({until:.2f}s) must be after \"at\" ({at:.2f}s)")
    for k in ("in", "out"):
        v = L.get(k)
        if v:
            fx = v if isinstance(v, str) else v.get("fx")
            if isinstance(v, dict):
                _keys(v, FX_KEYS, f"{w}.{k}", rep)
            _choice(fx, IN_OUT_FX, f"{w}.{k}", rep, "effect")
    lp = L.get("loop")
    for v in (lp if isinstance(lp, list) else [lp] if lp else []):
        fx = v if isinstance(v, str) else v.get("fx")
        if isinstance(v, dict):
            _keys(v, FX_KEYS, f"{w}.loop", rep)
        _choice(fx, LOOP_FX, f"{w}.loop", rep, "loop")
        if fx == "beat" and not bpm:
            rep.err(f"{w}.loop", "\"beat\" needs \"bpm\" at the top")
    for k in L.get("keys", []) or []:
        if not isinstance(k, dict) or "t" not in k:
            rep.err(w + ".keys", "every key needs \"t\", e.g. {\"t\": 0.5, \"x\": 540}")
            continue
        _keys(k, set(core.ANIM_PROPS) | {"t", "ease"}, w + ".keys", rep)
    for k in ("x", "y"):
        if k in L:
            try:
                parse_len(L[k], W if k == "x" else H)
            except ValueError:
                rep.err(w, f"bad {k} {L[k]!r}: use pixels (540) or a share (\"50%\")")
    if "anchor" in L:
        _choice(L["anchor"], list(core.ANCHORS), w + ".anchor", rep, "anchor")
    for k in ("color", "hl_color", "hl_text", "dim_color", "track"):
        if k in L:
            _color(L[k], vars_, f"{w}.{k}", rep)
    if "fill" in L:
        _color(L["fill"], vars_, f"{w}.fill", rep)
    if kind == "text":
        if "text" not in L and "count" not in L:
            rep.err(w, "needs \"text\" (or \"count\")")
        if L.get("reveal"):
            _choice(L["reveal"], REVEALS, w + ".reveal", rep, "reveal")
        if "font" in L:
            try:
                core.font_path(_spec_font(L["font"]))
            except ValueError as e:
                rep.err(w + ".font", str(e))
        if L.get("hl_style"):
            _choice(L["hl_style"], ["color", "box", "marker"], w + ".hl_style", rep, "highlight style")
        if L.get("case"):
            _choice(L["case"], ["upper", "lower"], w + ".case", rep, "case")
        txt = str(L.get("text", ""))
        if txt.count("**") % 2:
            rep.err(w, "unpaired ** in the text: accent words go like **this**")
        if L.get("reveal") in ("words", "letters", "typewriter", "scramble") and at is not None and until is not None:
            n = len(txt.split()) if L["reveal"] == "words" else len(txt.replace(" ", "").replace("*", ""))
            need = float(L.get("stagger", 0.08)) * n + float(L.get("unit_dur", 0.35))
            if need > until - at:
                rep.warn(w, f"the reveal needs {need:.1f}s but the layer is on screen {until - at:.1f}s: lower \"stagger\"")
        if L.get("reveal") == "karaoke" and at is not None and until is not None:
            need = len(txt.split()) * float(L.get("word_dur", 0.4))
            if need > until - at + 0.05:
                rep.warn(w, f"karaoke needs {need:.1f}s for {len(txt.split())} words; layer is on {until - at:.1f}s: lower \"word_dur\"")
    if kind in ("image", "video"):
        if "src" not in L:
            rep.err(w, "needs \"src\"")
        else:
            _file(L["src"], base, w + ".src", rep)
    if kind == "shape":
        _choice(L.get("shape", "rect"), ["rect", "pill", "bar", "circle", "ring", "line", "triangle", "polygon"], w + ".shape", rep, "shape")
    if kind == "group":
        for j, c in enumerate(L.get("layers", [])):
            _layer(c, f"{w} child {j + 1}", d, bpm, vars_, base, W, H, cv, rep)
    if kind == "custom":
        p = os.path.join(core.ROOT, "plugins", f"{L.get('plugin')}.py")
        if not os.path.exists(p):
            rep.err(w, f"plugin file plugins/{L.get('plugin')}.py not found")


_FONT_MAP = {}


def _spec_font(name):
    return _FONT_MAP.get(name, name)


def set_font_map(m):
    _FONT_MAP.clear()
    _FONT_MAP.update(m or {})


def layout_check(spec, base_dir, rep):
    """Render-free text checks: shrinking, safe zones for Reels buttons (sampled at a few moments)."""
    from .render import Timeline
    from .layers import state, sprite, layer_window
    tl = Timeline(spec, base_dir, warn=lambda m: None)
    W, H = tl.ctx.W, tl.ctx.H
    cv = spec.get("canvas", {})
    safe = cv.get("safe", "reels" if cv.get("h", 1920) / cv.get("w", 1080) > 1.6 else "none")
    top, bottom, right = (0.07, 0.2, 0.13) if safe == "reels" else (0, 0, 0)
    seen = set()
    for i, s in enumerate(tl.scenes):
        msgs = []
        tl.ctx.warn = msgs.append
        for j, L in enumerate(s["spec"].get("layers", [])):
            if L.get("type", "text") != "text":
                continue
            at, until = layer_window(L, s["dur"], tl.ctx.bpm)
            t = min(until - 1e-3, at + max(0.0, (until - at) * 0.6))
            st = state(L, t, s["dur"], tl.ctx)
            name = f"scene {i + 1} layer {j + 1} '{str(L.get('text', ''))[:20]}'"
            if not st:
                continue
            try:
                img, (ax, ay) = sprite(L, st, s["dur"], tl.ctx, s["cache"])
            except Exception as e:  # noqa: BLE001
                rep.err(name, str(e))
                continue
            tb = s["cache"].get(("text", id(L)))
            x0 = st["x"] - ax * st["scale"] + (tb.pad if tb else 0) * st["scale"]
            y0 = st["y"] - ay * st["scale"] + (tb.pad if tb else 0) * st["scale"]
            x1 = x0 + (tb.w if tb else img.width) * st["scale"]
            y1 = y0 + (tb.h if tb else img.height) * st["scale"]
            if x0 < -2 or x1 > W + 2 or y0 < -2 or y1 > H + 2:
                rep.err(name, f"text goes off the screen (box {int(x0)},{int(y0)}-{int(x1)},{int(y1)} on {W}x{H}): smaller size, max_w or move it")
            elif safe == "reels" and abs(st["rotate"]) < 1 and (y0 < H * top or y1 > H * (1 - bottom) or (x1 > W * (1 - right) + 2 and y1 > H * 0.55)):
                rep.warn(name, "text sits where Instagram/TikTok draw their buttons (top 7%, bottom 20%, right 13% in the lower half); "
                               "fine for decoration, move important words inward")
        # text blocks that are on screen together must not overlap
        for t in _sample_times(s["dur"]):
            boxes = []
            for j, L in enumerate(s["spec"].get("layers", [])):
                if L.get("type", "text") != "text":
                    continue
                at_, until_ = layer_window(L, s["dur"], tl.ctx.bpm)
                tb = s["cache"].get(("text", id(L)))
                if not (at_ <= t <= until_) or not tb or abs(float(L.get("rotate", 0))) > 1 or L.get("keys"):
                    continue
                ink = tb.draw(60.0).getchannel("A").getbbox()
                if not ink:
                    continue
                sc_ = float(L.get("scale", 1))
                ax, ay = core.ANCHORS.get(L.get("anchor", "center"), (0.5, 0.5))
                ox = core.parse_len(L.get("x", "50%"), W) - (tb.pad + ax * tb.w) * sc_
                oy = core.parse_len(L.get("y", "50%"), H) - (tb.pad + ay * tb.h) * sc_
                boxes.append((j, ox + ink[0] * sc_, oy + ink[1] * sc_, ox + ink[2] * sc_, oy + ink[3] * sc_,
                              str(L.get("text", L.get("count", "")))[:16]))
            for a in range(len(boxes)):
                for b in range(a + 1, len(boxes)):
                    A, B = boxes[a], boxes[b]
                    ov = min(A[3], B[3]) - max(A[1], B[1]), min(A[4], B[4]) - max(A[2], B[2])
                    if ov[0] > 4 and ov[1] > 4:
                        key = (i, A[0], B[0])
                        if key not in seen:
                            seen.add(key)
                            rep.err(f"scene {i + 1}", f"texts '{A[5]}' (layer {A[0] + 1}) and '{B[5]}' (layer {B[0] + 1}) overlap "
                                                      f"at {t:.1f}s by {int(ov[1])} px: move one (y), make it smaller, or show them at different times")
        for m in msgs:
            rep.warn(f"scene {i + 1}", m)
    tl.close()


def _sample_times(d):
    return [d * k / 6 for k in range(1, 6)] + [max(0.0, d - 0.05)]
