"""Video Studio: any style of short video from one JSON file (layers, animation, transitions, photos, clips).

  python studio.py styles                         list ready styles (styles/*.json)
  python studio.py new <style> my_reel            copy a style to reels/my_reel.json to edit
  python studio.py check reels/my_reel.json       find mistakes before rendering (always run it)
  python studio.py render reels/my_reel.json --sheet     contact sheet out/my_reel_sheet.png (fast, look at it)
  python studio.py render reels/my_reel.json --stills 1.2,3.5   single frames
  python studio.py render reels/my_reel.json --draft     half size, quick MP4
  python studio.py render reels/my_reel.json             final MP4 in out/
  python studio.py analyze reference/video.mp4    study a reference (video, picture or folder of screenshots)
  python studio.py compare out/analyze/<ref> out/my_reel.mp4    side by side with the reference
"""
import argparse
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
for _s in (sys.stdout, sys.stderr):  # Windows consoles and pipes default to cp1251/cp1252
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
sys.path.insert(0, ROOT)

from vs import spec as S  # noqa: E402
from vs.render import Timeline, build_audio, contact_sheet, encode  # noqa: E402


def _out(name, suffix):
    os.makedirs(os.path.join(ROOT, "out"), exist_ok=True)
    return os.path.join(ROOT, "out", name + suffix)


def cmd_styles(a):
    for f in sorted(os.listdir(os.path.join(ROOT, "styles"))):
        if f.endswith(".json"):
            m = json.load(open(os.path.join(ROOT, "styles", f), encoding="utf-8")).get("meta", {})
            print(f"{f[:-5]:18} {m.get('look', '')}\n{'':18} good for: {m.get('good_for', '')}")


def cmd_new(a):
    src = os.path.join(ROOT, "styles", a.style + ".json")
    if not os.path.exists(src):
        sys.exit(f"no style {a.style!r}; run: python studio.py styles")
    os.makedirs(os.path.join(ROOT, "reels"), exist_ok=True)
    dst = os.path.join(ROOT, "reels", a.name + ".json")
    if os.path.exists(dst) and not a.force:
        sys.exit(f"{dst} exists; add --force to overwrite")
    shutil.copy(src, dst)
    print(f"made {os.path.abspath(dst)} from style {a.style}. Change texts, colours and pictures, then run check.")


def _p(path):
    """A path as typed, or the same path inside the studio folder (the agent may run from anywhere)."""
    if os.path.exists(path) or os.path.isabs(path):
        return path
    alt = os.path.join(ROOT, path)
    return alt if os.path.exists(alt) else path


def _load(path):
    spec = S.load(_p(path))
    return spec, os.path.dirname(os.path.abspath(path))


def cmd_check(a, quiet=False):
    a.file = _p(a.file)
    spec, base = _load(a.file)
    rep = S.check(spec, base)
    if not rep.errors:
        S.layout_check(spec, base, rep)
    if not quiet or rep.errors:
        for e in rep.errors:
            print("ERROR  ", e)
        for w in rep.warnings:
            print("warning", w)
    if rep.errors:
        print(f"\n{len(rep.errors)} error(s): fix them and run check again.")
        sys.exit(1)
    if not quiet:
        print(f"OK: {len(spec['scenes'])} scenes, {getattr(rep, 'total', 0):.1f}s, {len(rep.warnings)} warning(s).")
    return spec, base


def cmd_render(a):
    spec, base = cmd_check(a, quiet=True)
    name = os.path.splitext(os.path.basename(a.file))[0]
    a.file = _p(a.file)
    scale = 0.5 if a.draft else 1.0
    tl = Timeline(spec, base, scale=scale, fps=(spec.get("canvas", {}).get("fps", 30) / 2 if a.draft else None))
    try:
        if a.sheet:
            p = contact_sheet(tl, _out(name, "_sheet.png"), every=a.every)
            print("sheet:", os.path.abspath(p))
            return
        if a.stills:
            for t in a.stills.split(","):
                p = _out(name, f"_{float(t):.2f}s.png")
                tl.frame(float(t)).save(p)
                print("still:", os.path.abspath(p))
            return
        out = _out(name, "_draft.mp4" if a.draft else ".mp4")
        wav = None
        if not a.mute:
            wav = build_audio(spec, tl, base, _out(name, "_audio.wav"))
        print(f"rendering {tl.total:.1f}s at {tl.out_size[0]}x{tl.out_size[1]} {tl.fps:g} fps")
        encode(tl, out, wav)
        if wav and os.path.exists(wav):
            os.remove(wav)
        print("video:", os.path.abspath(out))
    finally:
        tl.close()
    for w in tl.warnings[:10]:
        print("warning", w)


def cmd_analyze(a):
    from vs import analyze
    od = analyze.run(_p(a.ref), a.every, a.name, os.path.join(ROOT, "out"))
    print("analysis:", os.path.abspath(od))
    print(open(os.path.join(od, "report.md"), encoding="utf-8").read())
    print("Next: look at the pictures, fill style.md, then start from draft.json (copy it to reels/).")


def cmd_compare(a):
    from vs import analyze
    ref = _p(a.ref_dir)
    if not os.path.isdir(ref):
        ref = _p(os.path.join("out", "analyze", a.ref_dir))
    video = _p(a.video)
    if video.endswith(".json") or not os.path.exists(video):
        name = os.path.splitext(os.path.basename(video))[0]
        if name.endswith("_draft"):
            name = name[:-6]
        found = [c for c in (_out(name, ".mp4"), _out(name, "_draft.mp4")) if os.path.exists(c)]
        if not found:
            sys.exit(f"no video for {a.video!r}: render it first (python studio.py render reels/{name}.json --draft)")
        video = max(found, key=os.path.getmtime)
    print("compare:", os.path.abspath(analyze.compare(ref, video, a.n)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("styles").set_defaults(f=cmd_styles)
    p = sub.add_parser("new")
    p.add_argument("style")
    p.add_argument("name")
    p.add_argument("--force", action="store_true")
    p.set_defaults(f=cmd_new)
    p = sub.add_parser("check")
    p.add_argument("file")
    p.set_defaults(f=cmd_check)
    p = sub.add_parser("render")
    p.add_argument("file")
    p.add_argument("--sheet", action="store_true", help="contact sheet instead of a video")
    p.add_argument("--every", type=float, help="seconds between sheet frames")
    p.add_argument("--stills", help="comma separated seconds")
    p.add_argument("--draft", action="store_true", help="half size, half fps")
    p.add_argument("--mute", action="store_true", help="no sound")
    p.set_defaults(f=cmd_render)
    p = sub.add_parser("analyze")
    p.add_argument("ref", help="video file, picture, or folder of screenshots")
    p.add_argument("--every", type=float, default=0.5)
    p.add_argument("--name")
    p.set_defaults(f=cmd_analyze)
    p = sub.add_parser("compare")
    p.add_argument("ref_dir", help="out/analyze/<name> folder of the reference")
    p.add_argument("video", help="your MP4 or reel JSON")
    p.add_argument("--n", type=int, default=6)
    p.set_defaults(f=cmd_compare)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
