"""Put scenes together: backgrounds, layers, camera, transitions between scenes, global look, sound, MP4."""
import math
import os
import random
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from . import core
from .core import color, ease, parse_time
from .layers import Ctx, paste, render_bg, state

TRANSITIONS = ["cut", "fade", "fade-black", "fade-white", "slide-left", "slide-right", "slide-up", "slide-down",
               "cover-left", "cover-right", "cover-up", "cover-down", "zoom", "whip-left", "whip-right", "whip-up", "whip-down",
               "flash", "glitch", "iris", "wipe-left", "wipe-right", "wipe-up", "wipe-down", "blur", "blinds"]


class Timeline:
    def __init__(self, spec, base_dir, warn=None, scale=1.0, fps=None):
        self.spec = spec
        self.warnings = []
        self.ctx = Ctx(spec, base_dir, warn or self.warnings.append)
        if scale != 1.0:
            self.out_size = (int(self.ctx.W * scale) // 2 * 2, int(self.ctx.H * scale) // 2 * 2)
        else:
            self.out_size = (self.ctx.W, self.ctx.H)
        self.fps = fps or self.ctx.fps
        self.scenes = []
        t = 0.0
        bpm = spec.get("bpm")
        for i, sc in enumerate(spec["scenes"]):
            d = parse_time(sc.get("dur", 3), None, bpm)
            tr = sc.get("transition") or {"type": "cut"}
            if isinstance(tr, str):
                tr = {"type": tr}
            tr = dict(tr)
            tr["_dur"] = 0.0 if i == 0 or tr.get("type", "cut") == "cut" else min(d * 0.9, parse_time(tr.get("dur", 0.4), d, bpm))
            self.scenes.append(dict(spec=sc, start=t, dur=d, tr=tr, cache={}))
            t += d
        self.total = t
        fx = spec.get("effects", {})
        self.fx = fx
        self._vig = None
        self._scan = None

    def scene_at(self, t):
        for i, s in enumerate(self.scenes):
            if t < s["start"] + s["dur"] or i == len(self.scenes) - 1:
                return i
        return len(self.scenes) - 1

    def render_scene(self, i, t_local):
        s = self.scenes[i]
        sc, ctx = s["spec"], self.ctx
        t_local = max(0.0, min(s["dur"] - 1e-6, t_local))
        img = render_bg(sc.get("bg"), t_local, s["dur"], ctx)
        for L in sc.get("layers", []):
            st = state(L, t_local, s["dur"], ctx)
            if st:
                paste(img, L, st, s["dur"], ctx, s["cache"])
        cam = sc.get("camera")
        if cam:
            img = self._camera(img, cam, t_local, s["dur"])
        return img

    def _camera(self, img, cam, t, dur):
        p = t / max(1e-6, dur)
        e = ease(cam.get("ease", "inOut"), p)
        z = cam.get("zoom", [1, 1])
        zoom = float(z[0]) + (float(z[1]) - float(z[0])) * e if isinstance(z, list) else float(z)
        rot = cam.get("rotate", [0, 0])
        ang = float(rot[0]) + (float(rot[1]) - float(rot[0])) * e if isinstance(rot, list) else float(rot)
        pan = cam.get("pan", [[0, 0], [0, 0]])
        px = pan[0][0] + (pan[1][0] - pan[0][0]) * e
        py = pan[0][1] + (pan[1][1] - pan[0][1]) * e
        sh = float(cam.get("shake", 0))
        if sh:
            r = random.Random(int(t * self.ctx.fps))
            px += (r.random() - 0.5) * 2 * sh
            py += (r.random() - 0.5) * 2 * sh
        if self.ctx.bpm and cam.get("beat_zoom"):
            spb = 60 / float(self.ctx.bpm)
            zoom *= 1 + float(cam["beat_zoom"]) * math.exp(-((t % spb) / spb) * 7)
        if abs(zoom - 1) < 1e-4 and abs(ang) < 1e-3 and not px and not py:
            return img
        W, H = img.size
        out = img.transform((W, H), Image.AFFINE, _affine(W, H, zoom, ang, px, py), Image.BICUBIC)
        base = Image.new("RGBA", (W, H), img.getpixel((0, 0)))
        base.alpha_composite(out)
        return base

    def frame(self, t):
        i = self.scene_at(t)
        s = self.scenes[i]
        tl = t - s["start"]
        img = self.render_scene(i, tl)
        tr = s["tr"]
        if tr["_dur"] > 0 and tl < tr["_dur"]:
            prev = self.render_scene(i - 1, self.scenes[i - 1]["dur"] - 1e-6)
            p = ease(tr.get("ease", "inOut"), tl / tr["_dur"])
            img = transition(prev, img, tr["type"], p, tr, self.ctx, tl)
        img = self._global(img, t)
        if img.size != self.out_size:
            img = img.resize(self.out_size, Image.BILINEAR)
        return img.convert("RGB")

    def _global(self, img, t):
        fx, ctx = self.fx, self.ctx
        if not fx:
            return img
        W, H = img.size
        if fx.get("beat_zoom") and ctx.bpm:
            spb = 60 / float(ctx.bpm)
            z = 1 + float(fx["beat_zoom"]) * math.exp(-((t % spb) / spb) * 7)
            if z > 1.0005:
                img = img.transform((W, H), Image.AFFINE, _affine(W, H, z, 0, 0, 0), Image.BILINEAR)
        g = fx.get("grade")
        if g:
            rgb = img.convert("RGB")
            if "contrast" in g:
                rgb = ImageEnhance.Contrast(rgb).enhance(float(g["contrast"]))
            if "saturation" in g:
                rgb = ImageEnhance.Color(rgb).enhance(float(g["saturation"]))
            if "brightness" in g:
                rgb = ImageEnhance.Brightness(rgb).enhance(float(g["brightness"]))
            if "tint" in g:
                tc = color(g["tint"], ctx.vars)
                rgb = Image.blend(rgb, Image.new("RGB", rgb.size, tc[:3]), tc[3] / 255 * 0.5)
            img = rgb.convert("RGBA")
        if fx.get("rgb_split"):
            sp = int(fx["rgb_split"])
            r, g_, b, a = img.split()
            r = r.transform(r.size, Image.AFFINE, (1, 0, sp, 0, 1, 0))
            b = b.transform(b.size, Image.AFFINE, (1, 0, -sp, 0, 1, 0))
            img = Image.merge("RGBA", (r, g_, b, a))
        if fx.get("scanlines"):
            if self._scan is None:
                m = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                d = ImageDraw.Draw(m)
                a = int(255 * float(fx["scanlines"]))
                for y in range(0, H, 4):
                    d.line([(0, y), (W, y)], fill=(0, 0, 0, a), width=2)
                self._scan = m
            img.alpha_composite(self._scan)
        if fx.get("vignette"):
            if self._vig is None:
                yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
                r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2) / math.sqrt(2)
                a = (np.clip((r - 0.35) / 0.65, 0, 1) ** 1.6 * 255 * float(fx["vignette"])).astype(np.uint8)
                v = np.zeros((H, W, 4), np.uint8)
                v[..., 3] = a
                self._vig = Image.fromarray(v, "RGBA")
            img.alpha_composite(self._vig)
        if fx.get("grain"):
            if not getattr(self, "_grain", None):
                self._grain = []
                for k in range(6):
                    rng = np.random.default_rng(k)
                    n = rng.normal(0, 255 * float(fx["grain"]), (H // 2, W // 2))
                    g = np.zeros((H // 2, W // 2, 4), np.uint8)
                    g[..., :3] = 128 if True else 0
                    g[..., 3] = np.clip(np.abs(n) * 2, 0, 255).astype(np.uint8)
                    light = (n > 0)
                    g[light, :3] = 255
                    g[~light, :3] = 0
                    self._grain.append(Image.fromarray(g, "RGBA").resize((W, H), Image.NEAREST))
            img.alpha_composite(self._grain[int(t * ctx.fps) % 6])
        lb = fx.get("letterbox")
        if lb:
            h = int(core.parse_len(lb, H))
            d = ImageDraw.Draw(img)
            d.rectangle([0, 0, W, h], fill=(0, 0, 0, 255))
            d.rectangle([0, H - h, W, H], fill=(0, 0, 0, 255))
        fr = fx.get("frame")
        if fr:
            d = ImageDraw.Draw(img)
            w = int(fr.get("w", 18))
            d.rectangle([w // 2, w // 2, W - w // 2, H - w // 2], outline=color(fr.get("color", "#FFFFFF"), ctx.vars), width=w)
        return img

    def close(self):
        self.ctx.close()


def _affine(W, H, zoom, ang, px, py):
    """inverse affine for Image.transform: zoom/rotate around the centre, then move by px, py"""
    a = math.radians(ang)
    c, s = math.cos(a) / zoom, math.sin(a) / zoom
    cx, cy = W / 2, H / 2
    # output (x, y) -> input: R^-1 * ((x, y) - centre - pan) + centre
    return (c, s, cx - c * (cx + px) - s * (cy + py), -s, c, cy + s * (cx + px) - c * (cy + py))


def transition(a, b, kind, p, tr, ctx, tl):
    W, H = b.size
    if kind == "fade":
        return Image.blend(a, b, p)
    if kind in ("fade-black", "fade-white"):
        mid = Image.new("RGBA", (W, H), (0, 0, 0, 255) if kind == "fade-black" else (255, 255, 255, 255))
        return Image.blend(a, mid, p * 2) if p < 0.5 else Image.blend(mid, b, p * 2 - 1)
    if kind.startswith(("slide-", "cover-", "whip-")):
        d = kind.split("-", 1)[1]
        vx, vy = core.DIRS[d]
        out = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        if kind.startswith("cover-"):
            out.paste(a, (0, 0))
        else:
            out.paste(a, (int(round(vx * W * p)), int(round(vy * H * p))))
        out.paste(b, (int(round(-vx * W * (1 - p))), int(round(-vy * H * (1 - p)))))
        if kind.startswith("whip-"):
            k = math.sin(math.pi * p)
            if k > 0.05:
                if vx:
                    f = max(1, int(W / (1 + 40 * k)))
                    out = out.resize((f, H), Image.BILINEAR).resize((W, H), Image.BILINEAR)
                else:
                    f = max(1, int(H / (1 + 40 * k)))
                    out = out.resize((W, f), Image.BILINEAR).resize((W, H), Image.BILINEAR)
        return out
    if kind == "zoom":
        za = a.transform((W, H), Image.AFFINE, _affine(W, H, 1 + 0.5 * p, 0, 0, 0), Image.BICUBIC)
        zb = b.transform((W, H), Image.AFFINE, _affine(W, H, 0.8 + 0.2 * p, 0, 0, 0), Image.BICUBIC)
        base = Image.new("RGBA", (W, H), b.getpixel((0, 0)))
        base.alpha_composite(zb)
        za_full = Image.new("RGBA", (W, H), a.getpixel((0, 0)))
        za_full.alpha_composite(za)
        return Image.blend(za_full, base, p)
    if kind == "flash":
        img = a if p < 0.5 else b
        k = 1 - abs(p - 0.5) * 2
        return Image.blend(img, Image.new("RGBA", (W, H), color(tr.get("color", "#FFFFFF"), ctx.vars)), max(0.0, k) ** 1.5)
    if kind == "glitch":
        img = (a if p < 0.5 else b).copy()
        k = 1 - abs(p - 0.5) * 2
        rnd = random.Random(int(tl * 1000))
        arr = np.asarray(img).copy()
        for _ in range(int(14 * k) + 1):
            y0 = rnd.randrange(0, H)
            h = rnd.randrange(8, max(9, H // 12))
            sh = int((rnd.random() - 0.5) * 220 * k)
            arr[y0:y0 + h] = np.roll(arr[y0:y0 + h], sh, axis=1)
        sp = int(24 * k)
        if sp:
            arr[..., 0] = np.roll(arr[..., 0], sp, axis=1)
            arr[..., 2] = np.roll(arr[..., 2], -sp, axis=1)
        return Image.fromarray(arr, "RGBA")
    if kind == "iris":
        cx = core.parse_len(tr.get("x", "50%"), W)
        cy = core.parse_len(tr.get("y", "50%"), H)
        r = math.hypot(max(cx, W - cx), max(cy, H - cy)) * p
        m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(m).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
        return Image.composite(b, a, m)
    if kind.startswith("wipe-"):
        d = kind[5:]
        m = Image.new("L", (W, H), 0)
        box = {"right": [0, 0, W * p, H], "left": [W * (1 - p), 0, W, H], "down": [0, 0, W, H * p], "up": [0, H * (1 - p), W, H]}[d]
        ImageDraw.Draw(m).rectangle(box, fill=255)
        out = Image.composite(b, a, m)
        if tr.get("edge"):
            ed = ImageDraw.Draw(out)
            c = color(tr["edge"], ctx.vars)
            ew = int(tr.get("edge_w", 14))
            if d in ("right", "left"):
                x = box[2] if d == "right" else box[0]
                ed.rectangle([x - ew // 2, 0, x + ew // 2, H], fill=c)
            else:
                y = box[3] if d == "down" else box[1]
                ed.rectangle([0, y - ew // 2, W, y + ew // 2], fill=c)
        return out
    if kind == "blur":
        img = a if p < 0.5 else b
        k = 1 - abs(p - 0.5) * 2
        return img.filter(ImageFilter.GaussianBlur(30 * k))
    if kind == "blinds":
        n = int(tr.get("count", 8))
        m = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(m)
        bh = H / n
        for i in range(n):
            q = min(1.0, max(0.0, p * 1.6 - i * 0.6 / n))
            d.rectangle([0, i * bh, W, i * bh + bh * q], fill=255)
        return Image.composite(b, a, m)
    raise ValueError(f"unknown transition {kind!r}: {', '.join(TRANSITIONS)}")


# ------------------------------------------------------------------ output
def encode(tl, out_path, audio_path=None, progress=True, crf=18):
    W, H = tl.out_size
    n = int(round(tl.total * tl.fps))
    tmp = out_path + ".video.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", f"{tl.fps}",
           "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for f in range(n):
            img = tl.frame(f / tl.fps)
            proc.stdin.write(img.tobytes())
            if progress and (f % max(1, int(tl.fps)) == 0 or f == n - 1):
                sys.stdout.write(f"\r  frame {f + 1}/{n}")
                sys.stdout.flush()
    finally:
        proc.stdin.close()
        proc.wait()
    if progress:
        print()
    if proc.returncode:
        raise RuntimeError("ffmpeg failed while encoding video")
    if audio_path:
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", tmp, "-i", audio_path, "-map", "0:v", "-map", "1:a", "-c:v", "copy",
               "-c:a", "aac", "-b:a", "192k", "-shortest", out_path]
        subprocess.run(cmd, check=True)
        os.remove(tmp)
    else:
        os.replace(tmp, out_path)
    return out_path


def build_audio(spec, tl, base_dir, out_wav):
    """Returns a wav path for the reel's sound or None. Own track: audio.file; generated: audio.generate."""
    au = spec.get("audio")
    if not au:
        return None
    dur = tl.total
    if au.get("file"):
        src = tl.ctx.path(au["file"])
        if not os.path.exists(src):
            raise ValueError(f"audio file not found: {au['file']}")
        vol = float(au.get("volume", 1.0))
        fin = float(au.get("fade_in", 0))
        fout = float(au.get("fade_out", 1.0))
        af = [f"volume={vol}"]
        if fin:
            af.append(f"afade=t=in:st=0:d={fin}")
        if fout:
            af.append(f"afade=t=out:st={max(0, dur - fout):.3f}:d={fout}")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(float(au.get("offset", 0))), "-i", src, "-t", f"{dur:.3f}",
                        "-af", ",".join(af), "-ac", "2", "-ar", "44100", out_wav], check=True)
        return out_wav
    gen = au.get("generate")
    if gen is not None:
        from . import music
        bpm = float(spec.get("bpm") or gen.get("bpm") or 120)
        total_beats = int(math.ceil(dur * bpm / 60))
        cuts = [int(round(s["start"] * bpm / 60)) for s in tl.scenes[1:]]
        cfg = {"bpm": bpm, "music": dict(gen)}
        music.generate(cfg, total_beats, cuts, int(round(tl.fps)), out_wav, tail_s=0.2)
        return out_wav
    return None


def contact_sheet(tl, path, every=None, cols=5, thumb_w=216, times=None):
    """Frames at regular times with labels, so a person (or a model with vision) can check the whole reel at a glance."""
    if times is None:
        every = every or max(0.5, round(tl.total / 20, 2))
        times = [round(k * every, 2) for k in range(int(tl.total / every) + 1) if k * every < tl.total]
        if tl.total - times[-1] > every * 0.5:
            times.append(round(tl.total - 1 / tl.fps, 2))
    th = int(thumb_w * tl.out_size[1] / tl.out_size[0])
    rows = math.ceil(len(times) / cols)
    sheet = Image.new("RGB", (cols * (thumb_w + 8) + 8, rows * (th + 34) + 8), (24, 24, 28))
    d = ImageDraw.Draw(sheet)
    f = core.font("mono", 18)
    for k, t in enumerate(times):
        im = tl.frame(t).resize((thumb_w, th), Image.LANCZOS)
        x, y = 8 + (k % cols) * (thumb_w + 8), 8 + (k // cols) * (th + 34)
        sheet.paste(im, (x, y))
        sc = tl.scene_at(t)
        d.text((x, y + th + 6), f"{t:5.2f}s  #{sc + 1} {tl.scenes[sc]['spec'].get('id', '')}"[:24], font=f, fill=(220, 220, 220))
    sheet.save(path)
    return path
