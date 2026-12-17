"""Draws the sample pictures and the sample clip in assets/samples (original, made here, free to use)."""
import math
import os
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "samples")
os.makedirs(OUT, exist_ok=True)


def grad(w, h, c0, c1, angle=90):
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    a = math.radians(angle)
    p = ((xx - w / 2) * math.cos(a) + (yy - h / 2) * math.sin(a)) / (abs(w / 2 * math.cos(a)) + abs(h / 2 * math.sin(a))) / 2 + 0.5
    p = np.clip(p, 0, 1)[..., None]
    arr = np.array(c0, np.float32) * (1 - p) + np.array(c1, np.float32) * p
    return Image.fromarray(arr.astype(np.uint8), "RGB")


def product():
    """a stylised gaming PC case on a studio background"""
    im = grad(1200, 1500, (34, 36, 48), (10, 10, 14))
    d = ImageDraw.Draw(im, "RGBA")
    # floor glow
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([250, 1150, 950, 1330], fill=(120, 80, 255, 120))
    im.paste(glow.filter(ImageFilter.GaussianBlur(40)), (0, 0), glow.filter(ImageFilter.GaussianBlur(40)))
    d = ImageDraw.Draw(im, "RGBA")
    d.rounded_rectangle([380, 330, 820, 1230], 28, fill=(22, 23, 30), outline=(70, 72, 90), width=6)
    d.rounded_rectangle([420, 380, 780, 1180], 18, fill=(12, 13, 20), outline=(90, 60, 220), width=4)
    for i, y in enumerate((520, 760, 1000)):
        c = [(255, 60, 200), (90, 120, 255), (60, 220, 255)][i]
        for r in range(90, 20, -12):
            d.ellipse([600 - r, y - r, 600 + r, y + r], outline=c + (200 - r,), width=5)
        d.ellipse([585, y - 15, 615, y + 15], fill=(30, 30, 40))
    d.rectangle([450, 400, 750, 418], fill=(255, 60, 200, 160))
    im.save(os.path.join(OUT, "product.jpg"), quality=90)


def photos():
    specs = [((255, 170, 90), (200, 60, 90), "sun"), ((40, 120, 200), (10, 30, 70), "wave"), ((70, 160, 110), (20, 60, 40), "hills")]
    for k, (c0, c1, kind) in enumerate(specs):
        im = grad(1080, 1920, c0, c1)
        d = ImageDraw.Draw(im, "RGBA")
        if kind == "sun":
            d.ellipse([290, 500, 790, 1000], fill=(255, 235, 180, 230))
            for i in range(6):
                d.rectangle([0, 1300 + i * 70, 1080, 1330 + i * 70], fill=(120, 30, 70, 120))
        elif kind == "wave":
            for i in range(9):
                pts = [(x, 900 + i * 110 + 60 * math.sin(x / 140 + i)) for x in range(0, 1100, 20)]
                d.line(pts, fill=(160, 220, 255, 150), width=10)
        else:
            for i, (h, c) in enumerate([(1100, (120, 200, 140)), (1300, (60, 130, 90)), (1500, (30, 80, 55))]):
                pts = [(x, h + 120 * math.sin(x / 260 + i * 2)) for x in range(0, 1100, 20)] + [(1080, 1920), (0, 1920)]
                d.polygon(pts, fill=c + (255,))
        im.save(os.path.join(OUT, f"photo{k + 1}.jpg"), quality=88)


def clip():
    """4 s of a slow moving light streak, as a sample 'own footage' clip"""
    tmp = os.path.join(OUT, "_frames")
    os.makedirs(tmp, exist_ok=True)
    for f in range(96):
        t = f / 24
        im = grad(540, 960, (20, 20, 40), (60, 20, 80), 60 + 20 * t)
        d = ImageDraw.Draw(im, "RGBA")
        for i in range(5):
            x = (t * 140 + i * 130) % 700 - 80
            d.line([(x, 0), (x + 300, 960)], fill=(255, 160, 80, 70), width=30)
        im.save(os.path.join(tmp, f"{f:03d}.png"))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", "24", "-i", os.path.join(tmp, "%03d.png"), "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", os.path.join(OUT, "clip1.mp4")], check=True)
    for f in os.listdir(tmp):
        os.remove(os.path.join(tmp, f))
    os.rmdir(tmp)


if __name__ == "__main__":
    product()
    photos()
    clip()
    print("samples in", OUT)
