"""Layers and backgrounds. Every layer becomes a picture (sprite) plus a state (where, how big, how visible)."""
import importlib.util
import math
import os
import random

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import core
from .core import ANCHORS, color, ease, parse_len, parse_time
from .media import Clip, fit, load_image, round_mask
from .text import TextBlock


# ------------------------------------------------------------------ fills
def gradient(w, h, colors, angle=90, kind="linear", center=(0.5, 0.5), shift=0.0):
    """colors: list of colours or [colour, stop] pairs. angle 90 = top to bottom."""
    stops = []
    for i, c in enumerate(colors):
        if isinstance(c, (list, tuple)) and len(c) == 2 and not isinstance(c[0], (int, float)):
            stops.append((float(c[1]), c[0]))
        else:
            stops.append((i / max(1, len(colors) - 1), c))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    if kind == "radial":
        cx, cy = center[0] * w, center[1] * h
        r = math.hypot(max(cx, w - cx), max(cy, h - cy))
        pos = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / r
    else:
        a = math.radians(angle)
        dx, dy = math.cos(a), math.sin(a)
        proj = (xx - w / 2) * dx + (yy - h / 2) * dy
        half = abs(w / 2 * dx) + abs(h / 2 * dy)
        pos = proj / (2 * half) + 0.5
    pos = (pos + shift) % 1.0 if shift else np.clip(pos, 0, 1)
    out = np.zeros((h, w, 4), np.float32)
    stops.sort(key=lambda s: s[0])
    cols = [np.array(c, np.float32) for _, c in stops]
    ps = [p for p, _ in stops]
    out[:] = cols[0]
    for (p0, c0), (p1, c1) in zip(zip(ps, cols), zip(ps[1:], cols[1:])):
        m = (pos >= p0) & (pos <= p1)
        f = ((pos - p0) / max(1e-6, p1 - p0))[..., None]
        out[m] = (c0 + (c1 - c0) * f)[m]
    out[pos > ps[-1]] = cols[-1]
    return Image.fromarray(out.astype(np.uint8), "RGBA")


def fill_image(w, h, fill, vars_):
    """fill is a colour or {"colors": [...], "angle": 90, "kind": "linear|radial"}"""
    if isinstance(fill, dict):
        cols = [c if not isinstance(c, (list, tuple)) or len(c) != 2 else [color(c[0], vars_), c[1]] for c in fill["colors"]]
        cols = [color(c, vars_) if not isinstance(c, list) else c for c in cols]
        return gradient(w, h, cols, float(fill.get("angle", 90)), fill.get("kind", "linear"))
    return Image.new("RGBA", (w, h), color(fill, vars_))


def pattern(w, h, kind, col, size, offset, line=2, bg=None):
    img = Image.new("RGBA", (w, h), bg or (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = max(4, int(size))
    ox, oy = offset[0] % s, offset[1] % s
    if kind == "grid":
        for x in np.arange(ox - s, w + s, s):
            d.line([(x, 0), (x, h)], fill=col, width=line)
        for y in np.arange(oy - s, h + s, s):
            d.line([(0, y), (w, y)], fill=col, width=line)
    elif kind == "dots":
        r = max(1.5, s * 0.08)
        for x in np.arange(ox - s, w + s, s):
            for y in np.arange(oy - s, h + s, s):
                d.ellipse([x - r, y - r, x + r, y + r], fill=col)
    elif kind in ("stripes", "diagonal"):
        if kind == "stripes":
            for y in np.arange(oy - s, h + s, s):
                d.rectangle([0, y, w, y + s / 2], fill=col)
        else:
            for x in np.arange(-h + ox - s, w + s, s):
                d.polygon([(x, 0), (x + s / 2, 0), (x + s / 2 + h, h), (x + h, h)], fill=col)
    elif kind == "checker":
        for i, x in enumerate(np.arange(ox - 2 * s, w + s, s)):
            for j, y in enumerate(np.arange(oy - 2 * s, h + s, s)):
                if (i + j) % 2 == 0:
                    d.rectangle([x, y, x + s, y + s], fill=col)
    elif kind == "lines":
        for y in np.arange(oy - s, h + s, s):
            d.line([(0, y), (w, y)], fill=col, width=line)
    else:
        raise ValueError(f"unknown pattern {kind!r}: grid, dots, stripes, diagonal, checker, lines")
    return img


# ------------------------------------------------------------------ context
class Ctx:
    def __init__(self, spec, base_dir, warn):
        cv = spec.get("canvas", {})
        self.W, self.H = int(cv.get("w", 1080)), int(cv.get("h", 1920))
        self.fps = float(cv.get("fps", 30))
        self.lang = cv.get("lang", "")
        self.vars = dict(spec.get("vars", {}))
        self.fonts = dict(spec.get("fonts", {}))
        self.bpm = spec.get("bpm")
        self.base = base_dir
        self.warn = warn
        self.clips = {}
        self.plugins = {}
        self.margin = parse_len(cv.get("margin", 80), self.W)

    def font_name(self, name):
        return self.fonts.get(name, name)

    def path(self, p):
        if os.path.isabs(p):
            return p
        for base in (self.base, core.ROOT):
            q = os.path.join(base, p)
            if os.path.exists(q):
                return q
        return os.path.join(self.base, p)

    def clip(self, src, w, h, mode):
        k = (src, int(w), int(h), mode)
        if k not in self.clips:
            self.clips[k] = Clip(self.path(src), w, h, self.fps, mode)
        return self.clips[k]

    def plugin(self, name):
        if name not in self.plugins:
            p = os.path.join(core.ROOT, "plugins", f"{name}.py")
            if not os.path.exists(p):
                raise ValueError(f"plugin {name!r} not found: make plugins/{name}.py with def draw(canvas, t, layer, ctx)")
            spec = importlib.util.spec_from_file_location(f"vs_plugin_{name}", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            self.plugins[name] = m
        return self.plugins[name]

    def close(self):
        for c in self.clips.values():
            c.close()


# ------------------------------------------------------------------ background
def render_bg(bg, t, dur, ctx, size=None):
    W, H = size or (ctx.W, ctx.H)
    if bg is None:
        bg = {"type": "color", "color": ctx.vars.get("bg", "#000000")}
    if isinstance(bg, str):
        bg = {"type": "color", "color": bg}
    kind = bg.get("type", "color")
    v = ctx.vars
    p = t / max(1e-6, dur)
    if kind == "color":
        img = Image.new("RGBA", (W, H), color(bg.get("color", "$bg" if "bg" in v else "#000000"), v))
    elif kind in ("gradient", "radial"):
        cols = [color(c, v) for c in bg.get("colors", ["$bg", "$accent"])]
        ang = float(bg.get("angle", 90)) + float(bg.get("spin", 0)) * t
        img = gradient(W, H, cols, ang, "radial" if kind == "radial" else "linear",
                       tuple(bg.get("center", (0.5, 0.5))), float(bg.get("flow", 0)) * t)
    elif kind in ("image", "video"):
        kb = bg.get("kenburns") or {}
        z0, z1 = kb.get("zoom", [1.0, 1.0])
        pan = kb.get("pan", [[0, 0], [0, 0]])
        e = ease(kb.get("ease", "linear"), p)
        zoom = z0 + (z1 - z0) * e
        px = pan[0][0] + (pan[1][0] - pan[0][0]) * e
        py = pan[0][1] + (pan[1][1] - pan[0][1]) * e
        if kind == "image":
            src = load_image(ctx.path(bg["src"]))
            img = fit(src, W, H, bg.get("fit", "cover"), zoom, (px, py), tuple(bg.get("focus", (0.5, 0.5))))
            base = Image.new("RGBA", (W, H), color(bg.get("color", "#000000"), v))
            base.alpha_composite(img)
            img = base
        else:
            c = ctx.clip(bg["src"], W, H, bg.get("fit", "cover"))
            fr = c.frame(float(bg.get("start", 0)) + t * float(bg.get("speed", 1))).convert("RGBA")
            if zoom != 1 or px or py:
                fr = fit(fr, W, H, "cover", zoom, (px, py))
            img = fr
    elif kind == "pattern":
        base = bg.get("bg", "$bg" if "bg" in v else "#000000")
        mv = bg.get("move", [0, 0])
        img = pattern(W, H, bg.get("kind", "grid"), color(bg.get("color", "#FFFFFF22"), v), parse_len(bg.get("size", 80), W),
                      (float(mv[0]) * t, float(mv[1]) * t), int(bg.get("line", 2)), color(base, v))
    elif kind == "split":
        # two halves: left/right or top/bottom, each its own background
        a, b = bg["a"], bg["b"]
        vert = bg.get("dir", "vertical") == "vertical"
        pos = float(bg.get("at", 0.5))
        if "move" in bg:
            m0, m1 = bg["move"]
            pos = m0 + (m1 - m0) * ease(bg.get("ease", "inOut"), p)
        img = render_bg(a, t, dur, ctx, (W, H))
        other = render_bg(b, t, dur, ctx, (W, H))
        mask = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mask)
        if vert:
            md.rectangle([int(W * pos), 0, W, H], fill=255)
        else:
            md.rectangle([0, int(H * pos), W, H], fill=255)
        img = Image.composite(other, img, mask)
        if bg.get("line"):
            ld = ImageDraw.Draw(img)
            lw = int(bg.get("line_w", 6))
            lc = color(bg.get("line"), v)
            if vert:
                ld.rectangle([int(W * pos) - lw // 2, 0, int(W * pos) + lw // 2, H], fill=lc)
            else:
                ld.rectangle([0, int(H * pos) - lw // 2, W, int(H * pos) + lw // 2], fill=lc)
    else:
        raise ValueError(f"unknown background type {kind!r}: color, gradient, radial, image, video, pattern, split")
    ov = bg.get("overlay")
    if ov:
        if isinstance(ov, dict) and "colors" in ov:
            img.alpha_composite(fill_image(W, H, ov, v))
        else:
            img.alpha_composite(Image.new("RGBA", (W, H), color(ov, v)))
    for extra in bg.get("layers_pattern", []):
        mv = extra.get("move", [0, 0])
        img.alpha_composite(pattern(W, H, extra.get("kind", "grid"), color(extra.get("color", "#FFFFFF22"), v),
                                    parse_len(extra.get("size", 80), W), (float(mv[0]) * t, float(mv[1]) * t), int(extra.get("line", 2))))
    return img


# ------------------------------------------------------------------ layer state
def layer_window(L, scene_dur, bpm):
    at = parse_time(L.get("at", 0), scene_dur, bpm)
    until = parse_time(L.get("until", scene_dur), scene_dur, bpm)
    return at, until


def _fx(spec):
    if spec is None:
        return None
    if isinstance(spec, str):
        return {"fx": spec}
    return dict(spec)


def state(L, t, scene_dur, ctx):
    """Where and how the layer is at scene time t, or None when it is hidden."""
    W, H, bpm = ctx.W, ctx.H, ctx.bpm
    at, until = layer_window(L, scene_dur, bpm)
    if t < at - 1e-9 or t > until + 1e-9:
        return None
    st = {"x": parse_len(L.get("x", "50%"), W), "y": parse_len(L.get("y", "50%"), H), "scale": float(L.get("scale", 1)),
          "sx": 1.0, "rotate": float(L.get("rotate", 0)), "opacity": float(L.get("opacity", 1)),
          "blur": float(L.get("blur", 0)), "progress": float(L.get("progress", 1)), "tx": 0.0, "ty": 0.0,
          "split": 0.0, "wipe": None}
    keys = L.get("keys")
    if keys:
        for k in keys:
            for axis, full in (("x", W), ("y", H)):
                if axis in k and isinstance(k[axis], str):
                    k[axis] = parse_len(k[axis], full)
        for prop in core.ANIM_PROPS:
            st[prop] = core.keyframes(keys, t, prop, st[prop], scene_dur, bpm)
    rnd = random.Random(int(t * ctx.fps) * 7919 + hash(str(L.get("id", L.get("text", ""))[:20])) % 1000)
    fin = _fx(L.get("in"))
    if fin:
        d = parse_time(fin.get("dur", 0.45), scene_dur, bpm)
        p = (t - at) / max(1e-6, d)
        if p < 1:
            e = ease(fin.get("ease", core.DEFAULT_EASE_IN.get(fin["fx"], "out")), p)
            core.apply_fx(st, fin["fx"], 1 - e, True, fin, W, H, rnd)
    fout = _fx(L.get("out"))
    if fout:
        d = parse_time(fout.get("dur", 0.35), scene_dur, bpm)
        p = (t - (until - d)) / max(1e-6, d)
        if p > 0:
            e = ease(fout.get("ease", "in"), p)
            core.apply_fx(st, fout["fx"], e, False, fout, W, H, rnd)
    loops = L.get("loop")
    if loops:
        for lp in loops if isinstance(loops, list) else [loops]:
            core.apply_loop(st, _fx(lp), t, bpm, W, H, rnd)
    if st["opacity"] <= 0.003 or st["scale"] <= 0.001:
        return None
    st["t_local"] = t - at
    st["at"] = at
    st["until"] = until
    return st


# ------------------------------------------------------------------ sprites
def _box_size(L, ctx, default_w=None, default_h=None, src_size=None):
    W, H = ctx.W, ctx.H
    w = parse_len(L.get("w"), W)
    h = parse_len(L.get("h"), H)
    if src_size and (w is None or h is None):
        sw, sh = src_size
        if w is None and h is None:
            w = default_w or W
        if w is None:
            w = h * sw / sh
        if h is None:
            h = w * sh / sw
    return int(round(w if w is not None else (default_w or W))), int(round(h if h is not None else (default_h or H)))


def sprite(L, st, scene_dur, ctx, cache):
    """RGBA picture of the layer and its anchor point inside it."""
    kind = L.get("type", "text")
    v = ctx.vars
    ax, ay = ANCHORS.get(L.get("anchor", "center"), (0.5, 0.5))
    if kind == "text":
        key = ("text", id(L))
        if key not in cache:
            L.setdefault("_max_w", parse_len(L.get("max_w"), ctx.W, ctx.W - 2 * ctx.margin))
            if L.get("reveal") == "karaoke":
                L["_karaoke_span"] = float(L.get("word_dur", 0.4))
            cache[key] = TextBlock(L, ctx, ctx.warn)
        tb = cache[key]
        img = tb.draw(st["t_local"])
        bx, by, bw, bh = tb.anchor_box()
        return img, (bx + ax * bw, by + ay * bh)
    if kind == "image":
        src = load_image(ctx.path(L["src"]))
        w, h = _box_size(L, ctx, ctx.W * 0.7, None, src.size)
        kb = L.get("kenburns")
        if kb:
            p = st["t_local"] / max(1e-6, st["until"] - st["at"])
            e = ease(kb.get("ease", "linear"), p)
            z0, z1 = kb.get("zoom", [1.0, 1.12])
            pan = kb.get("pan", [[0, 0], [0, 0]])
            img = fit(src, w, h, L.get("fit", "cover"), z0 + (z1 - z0) * e,
                      (pan[0][0] + (pan[1][0] - pan[0][0]) * e, pan[0][1] + (pan[1][1] - pan[0][1]) * e))
        else:
            key = ("image", id(L), w, h)
            if key not in cache:
                cache[key] = fit(src, w, h, L.get("fit", "cover"))
            img = cache[key]
        w0, h0 = img.size
        img, pad = _decorate(img, L, ctx)
        return img, (pad + ax * w0, pad + ay * h0)
    if kind == "video":
        w, h = _box_size(L, ctx, ctx.W, ctx.H)
        c = ctx.clip(L["src"], w, h, L.get("fit", "cover"))
        img = c.frame(float(L.get("start", 0)) + st["t_local"] * float(L.get("speed", 1))).convert("RGBA")
        w0, h0 = img.size
        img, pad = _decorate(img, L, ctx)
        return img, (pad + ax * w0, pad + ay * h0)
    if kind == "shape":
        img = _shape(L, st, ctx)
        return img, (ax * img.width, ay * img.height)
    if kind in ("group", "custom"):
        canvas = Image.new("RGBA", (ctx.W, ctx.H), (0, 0, 0, 0))
        ox, oy = parse_len(L.get("x", "50%"), ctx.W), parse_len(L.get("y", "50%"), ctx.H)
        if kind == "group":
            t_scene = st["t_local"] + st["at"]
            for child in L.get("layers", []):
                cst = state(child, t_scene, scene_dur, ctx)
                if cst:
                    # child x/y are offsets from the group's point (px or % of the canvas), default 0
                    cst["x"] += ox + parse_len(child.get("x", 0), ctx.W) - parse_len(child.get("x", "50%"), ctx.W)
                    cst["y"] += oy + parse_len(child.get("y", 0), ctx.H) - parse_len(child.get("y", "50%"), ctx.H)
                    paste(canvas, child, cst, scene_dur, ctx, cache)
        else:
            mod = ctx.plugin(L["plugin"])
            span = max(1e-6, st["until"] - st["at"])
            mod.draw(canvas, st["t_local"], L, PluginCtx(ctx, st["t_local"] / span, st))
        return canvas, (ox, oy)
    raise ValueError(f"unknown layer type {kind!r}: text, image, video, shape, group, custom")


class PluginCtx:
    """What a plugin gets: canvas size, fps, colour and font helpers, easing, the layer's progress 0..1."""

    def __init__(self, ctx, progress, st):
        self.W, self.H, self.fps, self.vars = ctx.W, ctx.H, ctx.fps, ctx.vars
        self.progress, self.state = progress, st
        self.color = lambda c, a=None: color(c, ctx.vars, a)
        self.font = lambda name, size: core.font(ctx.font_name(name), size)
        self.ease = ease
        self.path = ctx.path


def _decorate(img, L, ctx):
    r = L.get("radius")
    if r or L.get("border"):
        img = img.copy()
    if r:
        img = round_mask(img, r)
    b = L.get("border")
    if b:
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([0, 0, img.width - 1, img.height - 1], int(r or 0), outline=color(b.get("color", "#FFFFFF"), ctx.vars),
                            width=int(b.get("w", 6)))
    s = L.get("shadow")
    if s:
        pad = int(s.get("blur", 30)) * 2 + 20
        out = Image.new("RGBA", (img.width + 2 * pad, img.height + 2 * pad), (0, 0, 0, 0))
        sh = Image.new("RGBA", img.size, color(s.get("color", "#00000088"), ctx.vars))
        sh.putalpha(img.getchannel("A").point(lambda a: a * color(s.get("color", "#00000088"), ctx.vars)[3] // 255))
        out.alpha_composite(sh, (pad + int(s.get("dx", 0)), pad + int(s.get("dy", 20))))
        out = out.filter(ImageFilter.GaussianBlur(float(s.get("blur", 30))))
        out.alpha_composite(img, (pad, pad))
        return out, pad
    return img, 0


def _shape(L, st, ctx):
    v = ctx.vars
    shape = L.get("shape", "rect")
    prog = max(0.0, min(1.0, st["progress"]))
    fill = L.get("fill", L.get("color"))
    stroke = L.get("stroke")
    sw = int(stroke.get("w", 6)) if stroke else 0
    sc = color(stroke.get("color", "#FFFFFF"), v) if stroke else None
    if shape in ("rect", "bar", "pill"):
        w, h = _box_size(L, ctx, 400, 120)
        img = Image.new("RGBA", (w + 2 * sw, h + 2 * sw), (0, 0, 0, 0))
        r = int(L.get("radius", h // 2 if shape == "pill" else 0))
        if shape == "bar":
            track = L.get("track")
            if track:
                ImageDraw.Draw(img).rounded_rectangle([sw, sw, sw + w, sw + h], r, fill=color(track, v))
            fw = int(w * prog)
            if fw > 0:
                part = fill_image(fw, h, fill or "$accent", v)
                m = Image.new("L", (fw, h), 0)
                ImageDraw.Draw(m).rounded_rectangle([0, 0, fw - 1, h - 1], min(r, fw // 2), fill=255)
                img.paste(part, (sw, sw), m)
            return img
        if fill is not None:
            part = fill_image(w, h, fill, v)
            m = Image.new("L", (w, h), 0)
            ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], r, fill=255)
            img.paste(part, (sw, sw), m)
        if stroke:
            ImageDraw.Draw(img).rounded_rectangle([sw // 2, sw // 2, w + sw + sw // 2 - 1, h + sw + sw // 2 - 1], r + sw // 2,
                                                  outline=sc, width=sw)
        return img
    if shape in ("circle", "ring"):
        r = parse_len(L.get("r", 80), ctx.W)
        size = int(2 * r + 2 * sw + 4)
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        box = [sw + 2, sw + 2, size - sw - 2, size - sw - 2]
        if shape == "circle":
            if fill is not None:
                part = fill_image(size, size, fill, v)
                m = Image.new("L", (size, size), 0)
                ImageDraw.Draw(m).ellipse(box, fill=255)
                img.paste(part, (0, 0), m)
            if stroke:
                d.ellipse(box, outline=sc, width=sw)
        else:
            width = int(L.get("width", 14))
            if L.get("track"):
                d.arc(box, 0, 360, fill=color(L["track"], v), width=width)
            if prog > 0:
                d.arc(box, -90, -90 + 360 * prog, fill=color(fill or "$accent", v), width=width)
        return img
    if shape == "line":
        x2 = parse_len(L.get("x2"), ctx.W, None)
        y2 = parse_len(L.get("y2"), ctx.H, None)
        x1 = parse_len(L.get("x", "50%"), ctx.W)
        y1 = parse_len(L.get("y", "50%"), ctx.H)
        if x2 is None:
            ln = parse_len(L.get("length", 400), ctx.W)
            ang = math.radians(float(L.get("angle", 0)))
            x2, y2 = x1 + ln * math.cos(ang), y1 + ln * math.sin(ang)
        width = int(L.get("width", 6))
        dx, dy = (x2 - x1) * prog, (y2 - y1) * prog
        pad = width + 2
        w, h = int(abs(x2 - x1)) + 2 * pad, int(abs(y2 - y1)) + 2 * pad
        img = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
        sx = pad if x2 >= x1 else w - pad
        sy = pad if y2 >= y1 else h - pad
        ImageDraw.Draw(img).line([(sx, sy), (sx + dx, sy + dy)], fill=color(fill or "$accent", v), width=width)
        # the anchor of a line is its start point
        L["_line_anchor"] = (sx / max(1, w), sy / max(1, h))
        return img
    if shape in ("triangle", "polygon"):
        pts = L.get("points") or [[0, 100], [50, 0], [100, 100]]
        w, h = _box_size(L, ctx, 200, 200)
        mx = max(p[0] for p in pts) or 1
        my = max(p[1] for p in pts) or 1
        img = Image.new("RGBA", (w + 2 * sw, h + 2 * sw), (0, 0, 0, 0))
        poly = [(sw + p[0] / mx * w, sw + p[1] / my * h) for p in pts]
        ImageDraw.Draw(img).polygon(poly, fill=color(fill, v) if fill else None, outline=sc, width=max(1, sw))
        return img
    raise ValueError(f"unknown shape {shape!r}: rect, pill, bar, circle, ring, line, triangle, polygon")


def paste(canvas, L, st, scene_dur, ctx, cache):
    """Draw one layer onto canvas (RGBA, canvas size) using its state."""
    img, (ax, ay) = sprite(L, st, scene_dur, ctx, cache)
    if L.get("shape") == "line" and L.get("type") == "shape":
        la = L.get("_line_anchor", (0, 0))
        ax, ay = la[0] * img.width, la[1] * img.height
    if st["wipe"]:
        direction, shown, entering = st["wipe"]
        if shown < 1:
            m = Image.new("L", img.size, 0)
            md = ImageDraw.Draw(m)
            w, h = img.size
            # entering: reveal along the direction; leaving: hide along it
            if entering:
                box = {"right": [0, 0, w * shown, h], "left": [w * (1 - shown), 0, w, h],
                       "down": [0, 0, w, h * shown], "up": [0, h * (1 - shown), w, h]}[direction]
            else:
                box = {"right": [w * (1 - shown), 0, w, h], "left": [0, 0, w * shown, h],
                       "down": [0, h * (1 - shown), w, h], "up": [0, 0, w, h * shown]}[direction]
            md.rectangle(box, fill=255)
            img = img.copy()
            img.putalpha(ImageChops.multiply(img.getchannel("A"), m))
    s = st["scale"]
    sx = s * st["sx"]
    if abs(sx - 1) > 1e-3 or abs(s - 1) > 1e-3:
        nw, nh = max(1, int(round(img.width * abs(sx)))), max(1, int(round(img.height * s)))
        img = img.resize((nw, nh), Image.BICUBIC)
        ax, ay = ax * abs(sx), ay * s
    if st["blur"] > 0.3:
        pad = int(st["blur"] * 2.5)
        big = Image.new("RGBA", (img.width + 2 * pad, img.height + 2 * pad), (0, 0, 0, 0))
        big.paste(img, (pad, pad))
        img = big.filter(ImageFilter.GaussianBlur(st["blur"]))
        ax, ay = ax + pad, ay + pad
    if abs(st["rotate"]) > 0.05:
        # rotate around the anchor: put the anchor in the middle of a bigger square first
        R = int(math.hypot(max(ax, img.width - ax), max(ay, img.height - ay))) + 2
        sq = Image.new("RGBA", (2 * R, 2 * R), (0, 0, 0, 0))
        sq.paste(img, (int(R - ax), int(R - ay)))
        img = sq.rotate(-st["rotate"], Image.BICUBIC)
        ax, ay = R, R
    op = st["opacity"]
    if op < 0.999:
        a = img.getchannel("A").point(lambda x: int(x * op))
        img = img.copy()
        img.putalpha(a)
    x = st["x"] + st["tx"] - ax
    y = st["y"] + st["ty"] - ay
    if st["split"] > 0.5:
        sp = int(st["split"])
        r, g, b, a = img.split()
        red = Image.merge("RGBA", (r, Image.new("L", img.size, 0), Image.new("L", img.size, 0), a.point(lambda v: v // 2)))
        blu = Image.merge("RGBA", (Image.new("L", img.size, 0), Image.new("L", img.size, 0), b, a.point(lambda v: v // 2)))
        _alpha_paste(canvas, red, int(x - sp), int(y))
        _alpha_paste(canvas, blu, int(x + sp), int(y))
    _alpha_paste(canvas, img, int(round(x)), int(round(y)))


def _alpha_paste(canvas, img, x, y):
    W, H = canvas.size
    if x >= W or y >= H or x + img.width <= 0 or y + img.height <= 0:
        return
    cx0, cy0 = max(0, -x), max(0, -y)
    cx1, cy1 = min(img.width, W - x), min(img.height, H - y)
    part = img.crop((cx0, cy0, cx1, cy1)) if (cx0 or cy0 or cx1 < img.width or cy1 < img.height) else img
    canvas.alpha_composite(part, (x + cx0, y + cy0))
