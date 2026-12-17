"""Small helpers shared by the whole studio: colours, fonts, time, easing, animation presets."""
import math
import os
import random
import re

from PIL import ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ------------------------------------------------------------------ colours
NAMED = {
    "white": "#FFFFFF", "black": "#000000", "red": "#FF3B30", "yellow": "#FFD60A", "green": "#30D158",
    "blue": "#0A84FF", "orange": "#FF9F0A", "pink": "#FF375F", "purple": "#BF5AF2", "gray": "#8E8E93",
    "grey": "#8E8E93", "transparent": "#00000000",
}


def color(value, vars=None, alpha=None):
    """'#RGB', '#RRGGBB', '#RRGGBBAA', 'rgb(1,2,3)', 'rgba(1,2,3,0.5)', a name or '$var'. Returns (r, g, b, a)."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        c = tuple(int(v) for v in value) + ((255,) if len(value) == 3 else ())
    else:
        v = str(value).strip()
        if v.startswith("$"):
            if not vars or v[1:] not in vars:
                raise ValueError(f"unknown colour variable {v}: add it to \"vars\"")
            return color(vars[v[1:]], vars, alpha)
        v = NAMED.get(v.lower(), v)
        m = re.match(r"rgba?\(([^)]*)\)", v)
        if m:
            p = [float(x) for x in m.group(1).split(",")]
            c = (int(p[0]), int(p[1]), int(p[2]), int(round((p[3] if len(p) > 3 else 1) * 255)))
        else:
            h = v.lstrip("#")
            if len(h) in (3, 4):
                h = "".join(ch * 2 for ch in h)
            if len(h) not in (6, 8) or not re.fullmatch(r"[0-9a-fA-F]+", h):
                raise ValueError(f"bad colour {value!r}: use #RRGGBB, rgb(), a name or $var")
            c = tuple(int(h[i:i + 2], 16) for i in range(0, len(h), 2))
            if len(c) == 3:
                c = c + (255,)
    if alpha is not None:
        c = c[:3] + (int(round(c[3] * alpha)),)
    return c


def mix(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))


# ------------------------------------------------------------------ fonts
FONT_ALIASES = {
    "black": "Inter-ExtraBold.otf", "heavy": "Inter-ExtraBold.otf", "inter-extrabold": "Inter-ExtraBold.otf",
    "bold": "Inter-Bold.otf", "inter-bold": "Inter-Bold.otf", "inter": "Inter-Bold.otf",
    "sans": "DejaVuSans.ttf", "sans-bold": "DejaVuSans-Bold.ttf",
    "serif": "DejaVuSerif.ttf", "serif-bold": "DejaVuSerif-Bold.ttf",
    "mono": "DejaVuSansMono.ttf", "mono-bold": "DejaVuSansMono-Bold.ttf",
}
FONT_DIRS = [os.path.join(ROOT, "fonts"), os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
             os.path.expanduser("~/AppData/Local/Microsoft/Windows/Fonts"), "/usr/share/fonts/truetype",
             "/usr/share/fonts", "/Library/Fonts", "/System/Library/Fonts"]
_fonts, _font_paths = {}, {}


def font_path(name):
    """A font alias (black, bold, serif, mono...), a file name in fonts/ or the Windows Fonts folder, or a full path."""
    if name in _font_paths:
        return _font_paths[name]
    n = FONT_ALIASES.get(str(name).lower(), str(name))
    found = None
    if os.path.isabs(n) and os.path.exists(n):
        found = n
    else:
        for d in FONT_DIRS:
            for cand in (n, n + ".ttf", n + ".otf"):
                p = os.path.join(d, cand)
                if os.path.exists(p):
                    found = p
                    break
            if found:
                break
        if not found:  # search sub-folders (Linux keeps fonts in family folders)
            for d in FONT_DIRS[3:]:
                if os.path.isdir(d):
                    for base, _, files in os.walk(d):
                        for cand in (n, n + ".ttf", n + ".otf"):
                            if cand in files:
                                found = os.path.join(base, cand)
                                break
                        if found:
                            break
                if found:
                    break
    if not found:
        raise ValueError(f"font {name!r} not found: use an alias ({', '.join(sorted(FONT_ALIASES))}), "
                         f"put the file into fonts/ or give a full path")
    _font_paths[name] = found
    return found


def font(name, size):
    k = (name, int(size))
    if k not in _fonts:
        _fonts[k] = ImageFont.truetype(font_path(name), max(4, int(size)))
    return _fonts[k]


# ------------------------------------------------------------------ time and positions
def parse_time(v, scene_dur=None, bpm=None, default=0.0):
    """seconds (1.5), beats ('2b' needs bpm), 'end', 'end-0.5', or a share of the scene ('50%')."""
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "")
    m = re.fullmatch(r"end([+-][\d.]+)?(b?)", s)
    if m:
        if scene_dur is None:
            raise ValueError(f"time {v!r} needs a scene")
        d = float(m.group(1) or 0)
        if m.group(2):
            d *= 60 / _need_bpm(bpm, v)
        return scene_dur + d
    if s.endswith("%"):
        if scene_dur is None:
            raise ValueError(f"time {v!r} needs a scene")
        return scene_dur * float(s[:-1]) / 100
    if s.endswith("b"):
        return float(s[:-1]) * 60 / _need_bpm(bpm, v)
    if s.endswith("s"):
        s = s[:-1]
    return float(s)


def _need_bpm(bpm, v):
    if not bpm:
        raise ValueError(f"time {v!r} is in beats: set \"bpm\" at the top of the file")
    return float(bpm)


def parse_len(v, full, default=None):
    """pixels (540) or a share of the canvas side ('50%')."""
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s.endswith("%"):
        return full * float(s[:-1]) / 100
    if s.endswith("px"):
        s = s[:-2]
    return float(s)


ANCHORS = {
    "center": (0.5, 0.5), "top": (0.5, 0), "bottom": (0.5, 1), "left": (0, 0.5), "right": (1, 0.5),
    "top-left": (0, 0), "top-right": (1, 0), "bottom-left": (0, 1), "bottom-right": (1, 1),
}


# ------------------------------------------------------------------ easing
def _back(x, s=1.70158):
    return 1 + (s + 1) * (x - 1) ** 3 + s * (x - 1) ** 2


def _bounce(x):
    n, d = 7.5625, 2.75
    if x < 1 / d:
        return n * x * x
    if x < 2 / d:
        x -= 1.5 / d
        return n * x * x + 0.75
    if x < 2.5 / d:
        x -= 2.25 / d
        return n * x * x + 0.9375
    x -= 2.625 / d
    return n * x * x + 0.984375


EASE = {
    "linear": lambda x: x,
    "in": lambda x: x ** 3, "out": lambda x: 1 - (1 - x) ** 3,
    "inOut": lambda x: 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2,
    "inQuad": lambda x: x * x, "outQuad": lambda x: 1 - (1 - x) ** 2,
    "outQuart": lambda x: 1 - (1 - x) ** 4, "inQuart": lambda x: x ** 4,
    "inExpo": lambda x: 0 if x <= 0 else 2 ** (10 * x - 10),
    "outExpo": lambda x: 1 if x >= 1 else 1 - 2 ** (-10 * x),
    "inOutExpo": lambda x: 0 if x <= 0 else 1 if x >= 1 else (2 ** (20 * x - 10) / 2 if x < 0.5 else (2 - 2 ** (-20 * x + 10)) / 2),
    "outBack": _back, "inBack": lambda x: 2.70158 * x ** 3 - 1.70158 * x ** 2,
    "outElastic": lambda x: 0 if x <= 0 else 1 if x >= 1 else 2 ** (-10 * x) * math.sin((x * 10 - 0.75) * 2 * math.pi / 3) + 1,
    "outBounce": _bounce,
    "sine": lambda x: -(math.cos(math.pi * x) - 1) / 2,
    "inOutQuad": lambda x: 2 * x * x if x < 0.5 else 1 - (-2 * x + 2) ** 2 / 2,
    "inOutQuart": lambda x: 8 * x ** 4 if x < 0.5 else 1 - (-2 * x + 2) ** 4 / 2,
    "inOutBack": lambda x: ((2 * x) ** 2 * (3.5949095 * 2 * x - 2.5949095)) / 2 if x < 0.5
    else ((2 * x - 2) ** 2 * (3.5949095 * (x * 2 - 2) + 2.5949095) + 2) / 2,
}
EASE_ALIASES = {"ease": "inOut", "easeOut": "out", "easeIn": "in", "easeInOut": "inOut", "smooth": "sine",
                "back": "outBack", "elastic": "outElastic", "bounce": "outBounce", "expo": "outExpo"}


def ease(name, x):
    x = 0.0 if x < 0 else 1.0 if x > 1 else x
    n = EASE_ALIASES.get(name or "out", name or "out")
    if n not in EASE:
        raise ValueError(f"unknown ease {name!r}: {', '.join(EASE)}")
    return EASE[n](x)


# ------------------------------------------------------------------ animation presets
DIRS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}
IN_OUT_FX = ["none", "fade", "rise", "drop", "pop", "zoom-in", "zoom-out", "stamp", "blur", "spin", "flip",
             "slide-left", "slide-right", "slide-up", "slide-down", "wipe-left", "wipe-right", "wipe-up", "wipe-down",
             "glitch", "swing"]
DEFAULT_EASE_IN = {"pop": "outBack", "stamp": "outExpo", "swing": "outBack", "glitch": "linear"}
LOOP_FX = ["float", "pulse", "wiggle", "shake", "spin", "drift", "blink", "beat", "breathe"]


def apply_fx(st, fx, a, entering, params, W, H, rnd=None):
    """Add an in/out preset to the state dict st. a=1 means fully away (hidden), a=0 means at rest."""
    if fx in (None, "none") or a == 0:
        return
    dist = params.get("dist")
    fade = params.get("fade", True)

    def fade_out():
        if fade:
            st["opacity"] *= max(0.0, min(1.0, 1 - a))

    if fx == "fade":
        st["opacity"] *= max(0.0, min(1.0, 1 - a))
    elif fx in ("rise", "drop"):
        d = parse_len(dist, H, 90)
        sign = 1 if fx == "rise" else -1
        st["ty"] += sign * d * a * (1 if entering else -1)
        fade_out()
    elif fx == "pop":
        st["scale"] *= max(0.0, 1 - 0.55 * a)
        fade_out()
    elif fx == "zoom-in":
        st["scale"] *= 1 + 0.6 * a if entering else max(0.0, 1 - 0.5 * a)
        fade_out()
    elif fx == "zoom-out":
        st["scale"] *= max(0.0, 1 - 0.45 * a) if entering else 1 + 0.6 * a
        fade_out()
    elif fx == "stamp":
        st["scale"] *= 1 + 1.6 * a
        st["opacity"] *= max(0.0, min(1.0, 1 - a * 1.4))
    elif fx == "blur":
        st["blur"] += 28 * a
        fade_out()
    elif fx == "spin":
        st["rotate"] += (140 if entering else -140) * a
        st["scale"] *= max(0.0, 1 - 0.4 * a)
        fade_out()
    elif fx == "flip":
        st["sx"] *= abs(1 - a) if a <= 1 else 0
    elif fx == "swing":
        st["rotate"] += 25 * a * (1 if entering else -1)
        st["ty"] += 40 * a
        fade_out()
    elif fx.startswith("slide-"):
        vx, vy = DIRS[fx[6:]]
        d = parse_len(dist, W if vx else H, (W if vx else H) * 0.8)
        k = -1 if entering else 1
        st["tx"] += k * vx * d * a
        st["ty"] += k * vy * d * a
        if params.get("fade", False):
            st["opacity"] *= max(0.0, 1 - a)
    elif fx.startswith("wipe-"):
        st["wipe"] = (fx[5:], max(0.0, min(1.0, 1 - a)), entering)
    elif fx == "glitch":
        r = rnd or random
        if a > 0.02:
            st["tx"] += (r.random() - 0.5) * 80 * a
            st["split"] += 18 * a
            if r.random() < 0.35 * a:
                st["opacity"] *= 0.25
            st["opacity"] *= max(0.0, min(1.0, 1.15 - a))
    else:
        raise ValueError(f"unknown effect {fx!r}: {', '.join(IN_OUT_FX)}")


def apply_loop(st, loop, t, bpm, W, H, rnd=None):
    fx = loop.get("fx")
    amp = loop.get("amp")
    speed = float(loop.get("speed", 1))
    if fx == "float":
        st["ty"] += parse_len(amp, H, 14) * math.sin(2 * math.pi * speed * t * 0.5)
    elif fx in ("pulse", "breathe"):
        a = float(amp if amp is not None else (0.04 if fx == "pulse" else 0.025))
        sp = speed * (2 if fx == "pulse" else 0.5)
        st["scale"] *= 1 + a * math.sin(2 * math.pi * sp * t)
    elif fx == "wiggle":
        st["rotate"] += float(amp if amp is not None else 4) * math.sin(2 * math.pi * speed * t)
    elif fx == "shake":
        r = rnd or random
        a = parse_len(amp, W, 8)
        st["tx"] += (r.random() - 0.5) * 2 * a
        st["ty"] += (r.random() - 0.5) * 2 * a
    elif fx == "spin":
        st["rotate"] += 360 * speed * t * (0.25)
    elif fx == "drift":
        v = loop.get("v", [30, 0])
        st["tx"] += float(v[0]) * t
        st["ty"] += float(v[1]) * t
    elif fx == "blink":
        if math.sin(2 * math.pi * speed * t) < 0:
            st["opacity"] *= float(loop.get("low", 0))
    elif fx == "beat":
        if not bpm:
            raise ValueError("loop \"beat\" needs \"bpm\" at the top of the file")
        spb = 60 / float(bpm)
        ph = (t % spb) / spb
        st["scale"] *= 1 + float(amp if amp is not None else 0.06) * math.exp(-ph * 7)
    else:
        raise ValueError(f"unknown loop {fx!r}: {', '.join(LOOP_FX)}")


ANIM_PROPS = ["x", "y", "scale", "sx", "rotate", "opacity", "blur", "progress", "tx", "ty"]


def keyframes(keys, t, prop, default, scene_dur, bpm):
    """Value of prop at time t from a list of keys [{"t": 0, "x": 100, "ease": "out"}, ...]."""
    pts = [(parse_time(k.get("t", 0), scene_dur, bpm), k[prop], k.get("ease", "inOut")) for k in keys if prop in k]
    if not pts:
        return default
    pts.sort(key=lambda p: p[0])
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, v0, _), (t1, v1, e) in zip(pts, pts[1:]):
        if t <= t1:
            if isinstance(v0, str) or isinstance(v1, str):
                return v1 if t >= t1 else v0
            f = ease(e, (t - t0) / max(1e-6, t1 - t0))
            return v0 + (v1 - v0) * f
    return pts[-1][1]
