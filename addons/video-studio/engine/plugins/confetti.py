"""Example plugin: falling confetti. Use in a scene:
{"type": "custom", "plugin": "confetti", "params": {"count": 80, "colors": ["$accent", "#FFFFFF"], "speed": 1.0}}

A plugin is one file plugins/<name>.py with def draw(canvas, t, layer, ctx):
  canvas  RGBA picture of the whole frame to draw on (ImageDraw.Draw(canvas) or canvas.alpha_composite)
  t       seconds since the layer appeared
  layer   the layer dict from the JSON (read your settings from layer["params"])
  ctx     ctx.W, ctx.H, ctx.fps, ctx.progress (0..1 over the layer's life), ctx.color("$accent"),
          ctx.font("head", 80), ctx.ease("outExpo", x), ctx.path("assets/x.png")
Keep it deterministic: the same t must give the same picture (use random.Random(seed), never random.random()).
"""
import math
import random

from PIL import ImageDraw


def draw(canvas, t, layer, ctx):
    p = layer.get("params", {})
    n = int(p.get("count", 60))
    cols = [ctx.color(c) for c in p.get("colors", ["$accent", "#FFFFFF"])]
    speed = float(p.get("speed", 1.0))
    d = ImageDraw.Draw(canvas)
    r = random.Random(int(p.get("seed", 7)))
    for i in range(n):
        x0 = r.random() * ctx.W
        v = (0.25 + r.random() * 0.5) * ctx.H * speed
        y = (r.random() * -ctx.H * 0.6) + v * t
        if y > ctx.H + 40:
            continue
        x = x0 + math.sin(t * (1 + r.random() * 2) + i) * 30
        s = 10 + r.random() * 14
        a = t * (2 + r.random() * 4) + i
        dx, dy = math.cos(a) * s, abs(math.sin(a)) * s * 0.5 + 3
        d.polygon([(x - dx, y - dy), (x + dx, y - dy), (x + dx, y + dy), (x - dx, y + dy)], fill=cols[i % len(cols)])
