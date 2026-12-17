"""Pictures and video clips: load, fit into a box, Ken Burns, read clip frames through ffmpeg."""
import json
import os
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageOps

_img_cache = {}


def load_image(path):
    if path not in _img_cache:
        im = Image.open(path)
        im = ImageOps.exif_transpose(im).convert("RGBA")
        _img_cache[path] = im
    return _img_cache[path]


def fit(im, w, h, mode="cover", zoom=1.0, pan=(0.0, 0.0), focus=(0.5, 0.5)):
    """Fit im into w x h. cover crops, contain letterboxes (transparent), stretch distorts.
    zoom > 1 pushes in, pan moves the crop in output pixels, focus says which part to keep when cropping."""
    w, h = max(1, int(round(w))), max(1, int(round(h)))
    iw, ih = im.size
    if mode == "stretch":
        return im.resize((w, h), Image.LANCZOS)
    if mode == "contain":
        s = min(w / iw, h / ih) * zoom
        r = im.resize((max(1, int(iw * s)), max(1, int(ih * s))), Image.LANCZOS)
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        out.alpha_composite(r, ((w - r.width) // 2 + int(pan[0]), (h - r.height) // 2 + int(pan[1])))
        return out
    s = max(w / iw, h / ih) * zoom
    cw, ch = w / s, h / s  # crop size in source pixels
    cx = focus[0] * iw - pan[0] / s
    cy = focus[1] * ih - pan[1] / s
    x0 = min(max(0, cx - cw / 2), iw - cw)
    y0 = min(max(0, cy - ch / 2), ih - ch)
    return im.resize((w, h), Image.LANCZOS, box=(x0, y0, x0 + cw, y0 + ch))


def round_mask(img, radius):
    if not radius:
        return img
    m = Image.new("L", img.size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, img.width - 1, img.height - 1], int(radius), fill=255)
    a = img.getchannel("A")
    img = img.copy()
    img.putalpha(Image.fromarray(np.minimum(np.asarray(a), np.asarray(m))))
    return img


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate",
                          "-show_entries", "format=duration", "-of", "json", path], capture_output=True, text=True)
    if out.returncode:
        raise ValueError(f"can't read video {path}: {out.stderr.strip()[:200]}")
    j = json.loads(out.stdout)
    v = next((s for s in j["streams"] if s["codec_type"] == "video"), None)
    if not v:
        raise ValueError(f"{path} has no video stream")
    a, b = v["r_frame_rate"].split("/")
    return dict(w=int(v["width"]), h=int(v["height"]), fps=float(a) / max(1.0, float(b)),
                dur=float(j["format"].get("duration", 0) or 0),
                audio=any(s["codec_type"] == "audio" for s in j["streams"]))


class Clip:
    """Reads frames of a clip, already scaled and cropped to w x h, at the reel's fps.
    Sequential reads are fast; going back restarts ffmpeg at the right second."""

    def __init__(self, path, w, h, fps, fit_mode="cover"):
        self.path, self.w, self.h, self.fps, self.fit = path, int(w), int(h), fps, fit_mode
        self.info = probe(path)
        self.proc, self.pos, self.last = None, -1, None
        self.start_s = 0.0

    def _open(self, t):
        self.close()
        if self.fit == "contain":
            vf = f"scale={self.w}:{self.h}:force_original_aspect_ratio=decrease,pad={self.w}:{self.h}:(ow-iw)/2:(oh-ih)/2:color=black"
        else:
            vf = f"scale={self.w}:{self.h}:force_original_aspect_ratio=increase,crop={self.w}:{self.h}"
        cmd = ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", self.path, "-an", "-vf", f"fps={self.fps},{vf}",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.start_s = t
        self.pos = int(round(t * self.fps)) - 1

    def frame(self, t):
        """RGB image of the clip at its own second t (loops past the end)."""
        dur = self.info["dur"] or 1e9
        if dur > 0.1:
            t = t % max(0.1, dur - 1 / self.fps)
        want = int(round(t * self.fps))
        if self.proc is None or want <= self.pos - 1 or want > self.pos + 3 * self.fps:
            if self.last is not None and want == self.pos:
                return self.last
            self._open(t)
        n = self.w * self.h * 3
        while self.pos < want:
            raw = self.proc.stdout.read(n)
            if len(raw) < n:
                break
            self.pos += 1
            self.last = Image.frombuffer("RGB", (self.w, self.h), raw, "raw", "RGB", 0, 1)
        if self.last is None:
            self.last = Image.new("RGB", (self.w, self.h), (0, 0, 0))
        return self.last

    def close(self):
        if self.proc:
            try:
                self.proc.stdout.close()
                self.proc.kill()
                self.proc.wait()
            except Exception:
                pass
        self.proc = None
