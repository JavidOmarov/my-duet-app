# Video Studio

Any style of short video from one JSON file: backgrounds, text, pictures, clips, shapes, animation, transitions, camera,
film look and music. Made for an AI agent: it writes the JSON, runs `check`, looks at the contact sheet, fixes, renders.
Needs Python 3.10+, `pip install -r requirements.txt` (Pillow, numpy) and ffmpeg. No browser, no paid API.

```
python studio.py styles                          ready styles (styles/*.json) with what each is good for
python studio.py new product-promo my_reel       copy a style to reels/my_reel.json
python studio.py check reels/my_reel.json        ALWAYS run: finds typos, wrong colours, overlapping or cut text
python studio.py render reels/my_reel.json --sheet          contact sheet out/my_reel_sheet.png: LOOK at it
python studio.py render reels/my_reel.json --stills 1.2,3.5 single frames to look at a moment closely
python studio.py render reels/my_reel.json --draft          quick half-size MP4
python studio.py render reels/my_reel.json                  final MP4 out/my_reel.mp4 (1080 wide, H.264 + AAC)
python studio.py analyze reference.mp4           study a reference video / a picture / a folder of screenshots
python studio.py compare <ref> reels/my_reel.json  reference (name or out/analyze/<ref>) and your newest render side by side
```

## Two ways to make a video

1. **From the library.** `styles` → pick the closest → `new` → change texts, colours (`vars`), pictures → check → sheet → render.
2. **From a reference.** `analyze` → look at `sheet_*.png`, `shots.png`, `strip_*.png` → fill `style.md` → copy `draft.json`
   to `reels/` (timing, colours, transitions already from the reference) → rebuild layers to match the look → check → sheet
   → render → `compare` → fix the biggest difference → repeat until it reads as the same style. Never copy the reference's
   logo, brand, people, footage or music: same style, own content.

## File

```json
{
 "meta": {"look": "...", "good_for": "...", "signature": "..."},
 "canvas": {"w": 1080, "h": 1920, "fps": 30, "lang": "ru", "margin": 80},
 "vars": {"bg": "#0A0A0A", "fg": "#FFFFFF", "accent": "#FFE500"},
 "fonts": {"head": "black", "body": "bold", "small": "mono"},
 "bpm": 120,
 "audio": {"generate": {"chords": ["Am", "F", "C", "G"]}},
 "effects": {"grain": 0.05, "vignette": 0.3},
 "scenes": [ {"id": "hook", "dur": "4b", "bg": "$bg", "transition": {"type": "flash", "dur": 0.2}, "camera": {...}, "layers": [...]} ]
}
```

- **canvas**: 1080×1920 Reels/Shorts/TikTok, 1080×1350 feed 4:5, 1080×1080 square, 1920×1080 YouTube. `lang` az/tr makes UPPER
  case of i → İ. `safe` "reels" (default for 9:16) warns about text under Instagram buttons; "none" switches it off.
- **vars**: colours by name, use as `"$accent"`. Colours: `#RRGGBB`, `#RRGGBBAA` (alpha), `rgb(…)`, names.
- **fonts**: your names → built-in fonts: `black` (Inter ExtraBold), `bold` (Inter Bold), `sans`, `sans-bold`, `serif`,
  `serif-bold`, `mono`, `mono-bold`, or a font file in `fonts/` or a path. Inter and DejaVu have Latin, Cyrillic, Azerbaijani.
- **Time**: seconds `1.5`, beats `"2b"` (needs `bpm`), `"end"`, `"end-0.5"`, share of the scene `"50%"`.
- **Positions and sizes**: pixels or `"50%"` of the canvas. `x`,`y` is where the layer's `anchor` sits:
  `center` (default), `top`, `bottom`, `left`, `right`, `top-left`, `top-right`, `bottom-left`, `bottom-right`.

## Scene

`dur`, `bg`, `transition` (how this scene comes in), `camera`, `layers` (drawn in order: first is at the back).

**bg** — a colour string, or `{"type": ...}`:
- `color` `{color}`; `gradient` `{colors, angle, spin (deg/s), flow (moving bands)}`; `radial` `{colors, center}`
- `image` `{src, fit: cover|contain, focus [x,y], kenburns: {zoom: [1,1.1], pan: [[0,0],[40,0]], ease}}`
- `video` `{src, start, speed, kenburns}` — your clip as the background
- `pattern` `{kind: grid|dots|stripes|diagonal|checker|lines, bg, color, size, line, move: [px/s x, px/s y]}`
- `split` `{a: bg, b: bg, dir: vertical|horizontal, at: 0.5, move: [0.9, 0.1], ease, line: colour, line_w}` — before/after
- any bg can add `overlay` (colour or gradient on top, e.g. `"#00000088"` to darken a photo)

**transition** `{type, dur, ease}`: `cut`, `fade`, `fade-black`, `fade-white`, `slide-left|right|up|down`,
`cover-left|right|up|down`, `zoom`, `whip-left|right|up|down`, `flash`, `glitch`, `iris`, `wipe-left|right|up|down`
(`color`, `edge_w` for a coloured edge), `blur`, `blinds` (`count`).

**camera** `{zoom: [1, 1.08], rotate: [0, 2], pan: [[0,0],[0,-40]], shake: px, beat_zoom: 0.03, ease}` — moves the whole scene.

## Layers

Common keys: `type` (text default), `id`, `at`, `until`, `x`, `y`, `anchor`, `scale`, `rotate`, `opacity`, `blur`,
`in`, `out`, `loop`, `keys`.

- **in / out**: a name or `{fx, dur, ease, dist}`: `fade`, `rise`, `drop`, `pop`, `zoom-in`, `zoom-out`, `stamp`, `blur`,
  `spin`, `flip`, `slide-left|right|up|down`, `wipe-left|right|up|down` (mask reveal), `glitch`, `swing`.
- **loop** while on screen: `float`, `pulse`, `wiggle`, `shake`, `spin`, `drift`, `blink`, `beat` (on the music), `breathe`;
  `{fx, amp, speed}`.
- **keys**: free animation `[{"t": 0, "x": 100, "opacity": 0}, {"t": "2b", "x": 500, "opacity": 1, "ease": "outExpo"}]`
  for `x y scale sx rotate opacity blur progress`.
- **ease**: `linear in out inOut inQuad outQuad inOutQuad inQuart outQuart inOutQuart inExpo outExpo inOutExpo outBack inBack
  inOutBack outElastic outBounce sine`.

**text** `{text, font, size, color, max_w, max_lines, align, line_h, tracking, case: upper|lower, stroke: {w, color},
box: {color, pad, radius}, shadow: {blur, dx, dy, color}}`
- `\n` in the text starts a new line. `**accent**` words get `hl_color`; `hl_style`: `color` | `box` (block behind, `hl_text` colour) | `marker`.
- `reveal`: `words`, `letters`, `lines`, `typewriter` (`cursor: true`), `scramble`, `karaoke` (`word_dur`, `dim_color`)
  with `stagger`, `unit_dur`, `unit_fx` (fade|rise|drop|pop|blur).
- `count`: `{from, to, dur, ease, prefix, suffix, thousands: " ", format}` — a number that counts.
- Too long text shrinks to fit and `check` warns. Fix the text, not the font size.

**image** `{src, w, h, fit, radius, border: {w, color}, shadow, kenburns}` — product shots, photos, logos you own.
**video** `{src, w, h, fit, start, speed, radius}` — a clip inside the frame (picture-in-picture).
**shape** `{shape: rect|pill|circle|ring|bar|line|triangle|polygon, w, h, r, radius, fill, stroke: {w, color}}`;
`bar`/`ring` take `progress` 0..1 and `track` colour; `line` takes `x2, y2, width, color` and draws with `progress`.
**group** `{x, y, layers}` — children use x/y as offsets from the group point; animate the group as one.
**custom** `{plugin, params}` — your own drawing in `plugins/<name>.py` (see `plugins/confetti.py`). Use it for anything the
list above can't do: particles, charts, a phone mock-up, hand-drawn lines.

## Effects (whole video)

`grain` 0..0.1, `vignette` 0..1, `scanlines` 0..1, `rgb_split` px, `grade` `{contrast, saturation, brightness, tint}`,
`letterbox` px or %, `frame` `{w, color}`, `beat_zoom` 0.01..0.04 (pulse on every beat).

## Sound

`audio: {"file": "music/track.mp3", "offset": 12.0, "volume": 0.9, "fade_in": 0.3, "fade_out": 1.0}` — music the user owns or
has rights to. Or `{"generate": {"chords": ["Am", "F", "C", "G"]}}` — a simple original beat at `bpm`. Cut on beats (`"4b"`)
so the picture moves with the music. `--mute` renders without sound.

## Rules that keep videos good

- One idea per scene, 1–3 short lines. Big text: headline 120–250 px on 1080 wide, body 48–70, small labels 30–40.
- Keep words inside the safe zone on 9:16 (not in the top 7 %, bottom 20 %, right 13 % low down).
- Contrast: light text on dark or the reverse; on photos add `overlay`, `box` or `shadow`.
- Look at the sheet every time. If something overlaps, is cut or unreadable, fix and check again before the final render.
- Facts, prices and promises only from the user. Fonts and samples here are free to use (licenses in `fonts/`).
