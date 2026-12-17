"""Text: wrap and shrink to fit, **accent words**, per-word / per-letter reveals, counters, karaoke captions."""
import math
import random
import re

from PIL import Image, ImageDraw, ImageFilter

from .core import color, ease, font, parse_time

REVEALS = ["none", "words", "letters", "lines", "typewriter", "scramble", "karaoke"]
SCRAMBLE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%&*+=<>/"


def upper(text, lang):
    if lang in ("az", "tr"):
        text = text.replace("i", "İ").replace("ı", "I")
    return text.upper()


def parse_rich(text):
    """'Save **50%** today' -> words [(word, accent, glued_to_previous)]; '\n' is its own token.
    Accent can sit inside a word: '«**AI**»' stays one word with no spaces."""
    out = []
    prev_space = True
    for part, hl in _split_hl(text):
        lines = part.split("\n")
        for line_i, line in enumerate(lines):
            if line_i:
                out.append(("\n", False, False))
                prev_space = True
            pieces = line.split(" ")
            for k, w in enumerate(pieces):
                if k > 0:
                    prev_space = True
                if w:
                    out.append((w, hl, not prev_space and bool(out) and out[-1][0] != "\n"))
                    prev_space = False
    return out


def _split_hl(text):
    parts = re.split(r"(\*\*.+?\*\*)", text, flags=re.S)
    for p in parts:
        if p.startswith("**") and p.endswith("**") and len(p) > 4:
            yield p[2:-2], True
        elif p:
            yield p, False


class TextBlock:
    """Lays a text out once; draw(t) renders it for one moment."""

    def __init__(self, L, ctx, warn):
        self.L, self.ctx = L, ctx
        vars_ = ctx.vars
        txt = str(L.get("text", ""))
        if L.get("case") == "upper":
            txt = upper(txt, ctx.lang)
        elif L.get("case") == "lower":
            txt = txt.lower()
        self.raw = txt
        self.counter = L.get("count")
        self.fontname = ctx.font_name(L.get("font", "bold"))
        self.size0 = float(L.get("size", 96))
        self.color = color(L.get("color", "$fg" if "fg" in vars_ else "#FFFFFF"), vars_)
        self.hl_color = color(L.get("hl_color", "$accent" if "accent" in vars_ else "#FFD60A"), vars_)
        self.hl_style = L.get("hl_style", "color")
        self.hl_text = color(L.get("hl_text", "$bg" if "bg" in vars_ else "#000000"), vars_)
        self.dim = color(L.get("dim_color", "#FFFFFF66"), vars_)
        self.align = L.get("align", "center")
        self.line_h = float(L.get("line_h", 1.08))
        self.tracking = float(L.get("tracking", 0))
        self.max_w = L.get("_max_w")
        self.max_lines = int(L.get("max_lines", 6))
        self.stroke = L.get("stroke")
        self.box = L.get("box")
        self.shadow = L.get("shadow")
        self.reveal = L.get("reveal", "none") or "none"
        self.stagger = float(L.get("stagger", 0.08))
        self.unit_dur = float(L.get("unit_dur", 0.35))
        self.unit_fx = L.get("unit_fx", "rise")
        self.seed = hash(txt) & 0xFFFF
        self._layout(warn)
        self._static = None

    # ---------------------------------------------------------- layout
    def _measure(self, word, f):
        if self.tracking:
            return sum(f.getlength(c) for c in word) + self.tracking * max(0, len(word) - 1)
        return f.getlength(word)

    def _layout(self, warn):
        text = self.raw
        if self.counter:
            c = self.counter
            # reserve room for the widest value
            text = self._count_text(max(abs(float(c.get("from", 0))), abs(float(c.get("to", 100)))), c)
        tokens = parse_rich(text) or [(" ", False, False)]
        size = self.size0
        while True:
            f = font(self.fontname, size)
            space = f.getlength(" ") + self.tracking
            lines, cur, cur_w = [], [], 0.0
            too_wide = False
            for w, hl, glue in tokens:
                if w == "\n":
                    lines.append(cur)
                    cur, cur_w = [], 0.0
                    continue
                ww = self._measure(w, f)
                if ww > self.max_w:
                    too_wide = True
                gap = 0.0 if glue else space
                add = ww if not cur else cur_w + gap + ww
                if cur and add > self.max_w and not glue:
                    lines.append(cur)
                    cur, cur_w = [(w, hl, ww, False)], ww
                else:
                    cur.append((w, hl, ww, glue and bool(cur)))
                    cur_w = add
            lines.append(cur)
            if (not too_wide and len(lines) <= self.max_lines) or size < self.size0 * 0.3:
                break
            size *= 0.93
        if size < self.size0 * 0.97:
            warn(f"text {self.raw[:30]!r} shrunk from {int(self.size0)} to {int(size)} px to fit "
                 f"(make it shorter or allow more lines)")
        if len(lines) > self.max_lines:
            warn(f"text {self.raw[:30]!r} needs {len(lines)} lines, max_lines is {self.max_lines}")
        self.size = size
        self.f = f
        asc, desc = f.getmetrics()
        self.asc = asc
        lh = size * self.line_h
        self.lh = lh
        self.space = space
        widths = [sum(w for _, _, w, _ in ln) + space * sum(1 for i, x in enumerate(ln) if i and not x[3]) for ln in lines]
        self.w = int(math.ceil(max(widths + [1])))
        self.h = int(math.ceil(lh * (len(lines) - 1) + asc + desc))
        # word placements (x, y_top, word, hl, width, line_index, word_index)
        self.words = []
        y = 0.0
        k = 0
        for li, (ln, lw) in enumerate(zip(lines, widths)):
            x = {"left": 0, "right": self.w - lw}.get(self.align, (self.w - lw) / 2)
            for i, (w, hl, ww, glue) in enumerate(ln):
                if i and not glue:
                    x += space
                self.words.append([x, y, w, hl, ww, li, k])
                x += ww
                k += 1
            y += lh
        self.n_lines = len(lines)
        self.n_chars = sum(len(w[2]) for w in self.words)
        pad = int(size * 0.35) + (int(self.stroke.get("w", 0)) if self.stroke else 0)
        if self.box:
            bp = self.box.get("pad", [int(size * 0.4), int(size * 0.22)])
            pad = max(pad, int(bp[0]) + 4, int(bp[1]) + 4)
        if self.hl_style == "box":
            pad = max(pad, int(size * 0.3))
        if self.shadow:
            pad += int(self.shadow.get("blur", 12)) * 2 + int(max(abs(self.shadow.get("dx", 0)), abs(self.shadow.get("dy", 8))))
        self.pad = pad

    def _count_text(self, v, c):
        fmt = c.get("format", "{:,.0f}")
        s = fmt.format(v).replace(",", c.get("thousands", " "))
        return f"{c.get('prefix', '')}{s}{c.get('suffix', '')}"

    # ---------------------------------------------------------- drawing
    def size_px(self):
        return self.w + 2 * self.pad, self.h + 2 * self.pad

    def anchor_box(self):
        """the text block's own rectangle inside the sprite (for anchors)"""
        return self.pad, self.pad, self.w, self.h

    def draw(self, t_local):
        """t_local: seconds since the layer appeared. Returns an RGBA sprite."""
        dynamic = self.reveal != "none" or self.counter
        if not dynamic and self._static is not None:
            return self._static
        W, H = self.size_px()
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        if self.box:
            b = self.box
            bp = b.get("pad", [int(self.size * 0.4), int(self.size * 0.22)])
            r = int(b.get("radius", int(self.size * 0.25)))
            d.rounded_rectangle([self.pad - bp[0], self.pad - bp[1], self.pad + self.w + bp[0], self.pad + self.h + bp[1]],
                                r, fill=color(b.get("color", "#000000AA"), self.ctx.vars))
        words = self.words
        if self.counter:
            words = self._counter_words(t_local)
        rnd = random.Random(self.seed + int(t_local * 30))
        char_i = 0
        n_units = {"words": len(words), "letters": self.n_chars, "lines": self.n_lines}.get(self.reveal, 1)
        for wi, (x, y, w, hl, ww, li, k) in enumerate(words):
            col = self.hl_color if hl and self.hl_style == "color" else self.color
            x0, y0 = self.pad + x, self.pad + y
            if self.reveal == "karaoke":
                span = self.L.get("_karaoke_span", 0.4)
                cur = int(t_local / span)
                on = k == cur
                if k > cur:
                    col = self.dim
                if on:
                    bx = int(self.size * 0.14)
                    d.rounded_rectangle([x0 - bx, y0 + self.asc * 0.05 - bx * 0.5, x0 + ww + bx, y0 + self.asc * 1.18 + bx * 0.6],
                                        int(self.size * 0.18), fill=self.hl_color)
                    col = self.hl_text
                self._word(d, img, x0, y0, w, col, 1.0, 0, 0)
                char_i += len(w)
                continue
            if hl and self.hl_style in ("box", "marker"):
                a = self._unit_alpha(t_local, k, li, char_i, len(w))[0] if self.reveal != "none" else 1
                if a > 0:
                    if self.hl_style == "box":
                        bx = int(self.size * 0.12)
                        box = [x0 - bx, y0 + self.asc * 0.08 - bx * 0.4, x0 + ww + bx, y0 + self.asc * 1.12 + bx * 0.4]
                    else:
                        box = [x0 - 6, y0 + self.asc * 0.55, x0 + ww + 6, y0 + self.asc * 1.1]
                    c = self.hl_color[:3] + (int(self.hl_color[3] * a),)
                    d.rounded_rectangle(box, int(self.size * 0.12), fill=c)
                    if self.hl_style == "box":
                        col = self.hl_text
            if self.reveal in ("none",):
                self._word(d, img, x0, y0, w, col, 1.0, 0, 0)
            elif self.reveal in ("words", "lines"):
                a, dy = self._unit_alpha(t_local, k, li, char_i, len(w))
                if a > 0:
                    self._word(d, img, x0, y0 + dy, w, col, a, 0, 0)
            elif self.reveal in ("letters", "typewriter", "scramble"):
                cx = x0
                for ci, ch in enumerate(w):
                    a, dy = self._unit_alpha(t_local, k, li, char_i + ci, 1)
                    shown = ch
                    if self.reveal == "scramble":
                        settle = self.stagger * (char_i + ci) + self.unit_dur
                        if t_local < settle:
                            if t_local < self.stagger * (char_i + ci) * 0.4:
                                a = 0
                            else:
                                shown = rnd.choice(SCRAMBLE_CHARS)
                                a = 1
                        else:
                            a, dy = 1, 0
                    if a > 0:
                        self._word(d, img, cx, y0 + dy, shown, col, a, 0, 0)
                    cx += self.f.getlength(ch) + self.tracking
            char_i += len(w)
        if self.reveal == "typewriter" and self.L.get("cursor", True):
            shown = int(t_local / max(1e-3, self.stagger))
            if shown < self.n_chars or int(t_local * 2) % 2 == 0:
                cx, cy = self._cursor_pos(min(shown, self.n_chars))
                d.rectangle([cx + 4, cy + self.asc * 0.1, cx + 4 + max(3, self.size * 0.06), cy + self.asc * 1.05], fill=self.hl_color)
        if self.shadow:
            img = self._with_shadow(img)
        if not dynamic:
            self._static = img
        return img

    def _cursor_pos(self, n):
        c = 0
        for x, y, w, hl, ww, li, k in self.words:
            if c + len(w) >= n:
                return self.pad + x + self._measure(w[: n - c], self.f), self.pad + y
            c += len(w)
        x, y, w, hl, ww, li, k = self.words[-1]
        return self.pad + x + ww, self.pad + y

    def _unit_alpha(self, t, k, li, ci, n):
        unit = {"words": k, "lines": li, "letters": ci, "typewriter": ci, "scramble": ci}.get(self.reveal, 0)
        t0 = self.stagger * unit
        if self.reveal == "typewriter":
            return (1.0 if t >= t0 else 0.0), 0
        p = (t - t0) / max(1e-3, self.unit_dur)
        if p <= 0:
            return 0.0, 0
        if p >= 1:
            return 1.0, 0
        e = ease("out", p)
        fx = self.unit_fx
        if fx == "rise":
            return min(1.0, p * 1.6), (1 - e) * self.size * 0.45
        if fx == "drop":
            return min(1.0, p * 1.6), -(1 - e) * self.size * 0.45
        if fx == "pop":
            return min(1.0, p * 2), 0
        return e, 0

    def _word(self, d, img, x, y, w, col, a, dx, dy):
        c = col[:3] + (int(col[3] * a),)
        sk = {}
        if self.stroke:
            sk = dict(stroke_width=int(self.stroke.get("w", 4)),
                      stroke_fill=color(self.stroke.get("color", "#000000"), self.ctx.vars, a))
        if self.tracking:
            cx = x
            for ch in w:
                d.text((cx + dx, y + dy), ch, font=self.f, fill=c, **sk)
                cx += self.f.getlength(ch) + self.tracking
        else:
            d.text((x + dx, y + dy), w, font=self.f, fill=c, **sk)

    def _with_shadow(self, img):
        s = self.shadow
        a = img.getchannel("A")
        sh = Image.new("RGBA", img.size, color(s.get("color", "#00000099"), self.ctx.vars))
        sh.putalpha(a.point(lambda v: v * color(s.get("color", "#00000099"), self.ctx.vars)[3] // 255))
        sh = sh.filter(ImageFilter.GaussianBlur(float(s.get("blur", 12))))
        out = Image.new("RGBA", img.size, (0, 0, 0, 0))
        out.alpha_composite(sh, (int(s.get("dx", 0)), int(s.get("dy", 8))))
        out.alpha_composite(img)
        return out

    def _counter_words(self, t):
        c = self.counter
        p = ease(c.get("ease", "out"), t / max(1e-3, parse_time(c.get("dur", 1.2), None, self.ctx.bpm)))
        v0, v1 = float(c.get("from", 0)), float(c.get("to", 100))
        txt = self._count_text(v0 + (v1 - v0) * p, c)
        ww = self._measure(txt, self.f)
        x = {"left": 0, "right": self.w - ww}.get(self.align, (self.w - ww) / 2)
        return [[x, 0, txt, bool(c.get("accent")), ww, 0, 0]]
