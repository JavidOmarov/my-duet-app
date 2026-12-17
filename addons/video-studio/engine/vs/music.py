"""Music: either generate a beat that matches the scenes, or read your own track.
Both give per-frame envelopes (kick, bass, bass_pitch, arp, hat) that move the dot."""
import json
import subprocess
import wave
import numpy as np

SR = 44100
NOTES = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6, "Gb": 6,
         "G": 7, "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11}


def mtof(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def parse_chord(name):
    root = name[:2] if len(name) > 1 and name[1] in "#b" else name[:1]
    rest = name[len(root):]
    minor = rest.startswith("m") and not rest.startswith("maj")
    n = NOTES[root]
    bass = 24 + n if n >= 5 else 36 + n
    r3 = 53 + (n - 5) % 12
    tri = [r3, r3 + (3 if minor else 4), r3 + 7]
    return mtof(bass), [mtof(m) for m in tri]


def _env(n, decay):
    return np.exp(-np.arange(n) / SR / decay)


def _onepole(x, a):
    y = np.empty_like(x)
    acc = float(x[0])
    for k in range(len(x)):
        acc += a * (x[k] - acc)
        y[k] = acc
    return y


def envelopes_from_stems(stems, fps, nf, freq=None):
    spf = SR // fps
    out = {}
    for k, s in stems.items():
        r = np.array([np.sqrt(np.mean(s[i * spf:(i + 1) * spf] ** 2)) if i * spf < len(s) else 0 for i in range(nf)])
        r = r / (r.max() + 1e-9)
        out[k] = _smooth(r)
    if freq is not None:
        fp = np.array([freq[min(len(freq) - 1, i * spf)] for i in range(nf)])
        fp = np.log2(np.maximum(fp, 1) / max(1, fp.min()))
        out["bass_pitch"] = [round(float(v), 4) for v in fp / (fp.max() + 1e-9)]
    return out


def _smooth(r, release=0.78):
    sm, prev = [], 0.0
    for v in r:
        prev = v if v > prev else prev * release
        sm.append(round(float(prev), 4))
    return sm


def generate(cfg, total_beats, cut_beats, fps, wav_path, tail_s=1.5):
    m = cfg.get("music", {})
    bpm = float(cfg["bpm"])
    spb = 60 / bpm
    chords = [parse_chord(c) for c in m.get("chords", ["Am", "F", "C", "G"])]
    pattern = m.get("bass_pattern", [0, 0, 12, 0, 7, 0, 12, 10])
    rng = np.random.default_rng(m.get("seed", 7))
    drum_end = max(4, total_beats - m.get("outro_beats", 4))
    arp_from = m.get("arp_from_beat", cut_beats[0] if cut_beats else 8)
    dur = total_beats * spb + tail_s
    N = int(SR * dur)
    stems = {k: np.zeros(N) for k in ["kick", "clap", "hat", "bass", "pad", "arp", "whoosh"]}
    vol = m.get("volumes", {})

    def add(name, sig, t):
        i = int(t * SR)
        j = min(N, i + len(sig))
        if j > i:
            stems[name][i:j] += sig[: j - i]

    def kick():
        n = int(0.45 * SR)
        t = np.arange(n) / SR
        f = 45 + 95 * np.exp(-t / 0.04)
        return np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.16) * 0.9

    def noise(n):
        return np.diff(rng.standard_normal(n), prepend=0)

    def pluck(freq, amp=0.06):
        n = int(0.35 * SR)
        t = np.arange(n) / SR
        s = 2 * np.abs(2 * ((t * freq) % 1) - 1) - 1
        return s * _env(n, 0.12) * np.minimum(1, t / 0.003) * amp

    for b in range(drum_end):
        t = b * spb
        add("kick", kick(), t)
        if b % 2 == 1:
            add("clap", noise(int(0.22 * SR)) * _env(int(0.22 * SR), 0.05) * 0.2, t)
        add("hat", noise(int(0.05 * SR)) * _env(int(0.05 * SR), 0.012) * 0.1, t + spb / 2)
        if b >= arp_from:
            for q in (0.25, 0.75):
                add("hat", noise(int(0.05 * SR)) * _env(int(0.05 * SR), 0.012) * 0.06, t + q * spb)
    add("kick", kick() * 1.1, drum_end * spb)

    # gliding bass: continuous pitch with portamento, so the dot can follow it
    target, amp = np.zeros(N), np.zeros(N)
    for b in range(drum_end):
        root = chords[(b // 4) % len(chords)][0]
        for k in range(2):
            step = (b % 4) * 2 + k
            i0, i1 = int((b * spb + k * spb / 2) * SR), int((b * spb + (k + 1) * spb / 2) * SR)
            target[i0:i1] = root * 2 * 2 ** (pattern[step % len(pattern)] / 12)
            amp[i0:i1] = 0.45 + 0.55 * _env(i1 - i0, 0.12)
    e0 = int(drum_end * spb * SR)
    target[e0:] = chords[0][0] * 2
    amp[e0:] = _env(N - e0, 0.5)
    freq = _onepole(target, 1 / (0.035 * SR))
    ph = 2 * np.pi * np.cumsum(freq) / SR
    saw = 2 * ((ph / (2 * np.pi)) % 1) - 1
    stems["bass"] = (0.55 * np.sin(ph) + 0.35 * _onepole(saw, 0.06)) * amp * 0.55

    for b in range(0, total_beats, 4):
        tones = chords[(b // 4) % len(chords)][1]
        L = 4 * spb if b + 4 < total_beats else 4 * spb + tail_s
        n = int(L * SR)
        t = np.arange(n) / SR
        for f in tones:
            for det in (0.997, 1.003):
                s = 2 * np.abs(2 * ((t * f * det) % 1) - 1) - 1
                add("pad", s * np.minimum(1, t / 0.08) * 0.025, b * spb)
    kenv = np.zeros(N)
    for b in range(drum_end + 1):
        i = int(b * spb * SR)
        n = min(N - i, int(spb * SR))
        kenv[i:i + n] = np.maximum(kenv[i:i + n], _env(n, 0.12))
    stems["pad"] *= 1 - 0.65 * kenv

    arp = [0, 1, 2, 3, 2, 1, 2, 3]
    for b in range(arp_from, drum_end):
        tones = chords[(b // 4) % len(chords)][1]
        tones = tones + [tones[0] * 2]
        for k in range(4):
            add("arp", pluck(tones[arp[(b % 2) * 4 + k]] * 2), b * spb + k * spb / 4)

    for cut in cut_beats:
        n = int(spb * SR)
        add("whoosh", noise(n) * np.linspace(0, 1, n) ** 2.5 * 0.10, cut * spb - n / SR)

    for k, v in vol.items():
        if k in stems:
            stems[k] *= float(v)
    mix = np.tanh(sum(stems.values()) * 1.4)
    mix /= np.max(np.abs(mix)) / 0.89
    fade = int(0.8 * SR)
    mix[-fade:] *= np.linspace(1, 0, fade)
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((mix * 32767).astype(np.int16).tobytes())
    nf = int(dur * fps)
    return envelopes_from_stems(stems, fps, nf, freq)


# ------------------------------------------------------------------ your own track
def decode(path, offset=0.0, dur=None, sr=22050):
    cmd = ["ffmpeg", "-v", "error", "-ss", str(offset), "-i", path]
    if dur:
        cmd += ["-t", str(dur)]
    cmd += ["-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    x = np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, dtype=np.float32)
    return x, sr


def _bands(x, sr, fps, nf):
    hop = sr / fps
    win = 2048
    w = np.hanning(win)
    fr = np.fft.rfftfreq(win, 1 / sr)
    pad = np.concatenate([np.zeros(win), x, np.zeros(win)])
    spec = np.zeros((nf, len(fr)))
    for i in range(nf):
        c = int(i * hop) + win
        seg = pad[c - win // 2:c + win // 2]
        if len(seg) == win:
            spec[i] = np.abs(np.fft.rfft(seg * w))
    return spec, fr


def _norm(v, q=97):
    v = np.asarray(v, float)
    top = np.percentile(v, q) + 1e-9
    return np.clip(v / top, 0, 1)


def analyze(path, fps, nf, offset=0.0):
    """per-frame envelopes from a real song (mp3/wav/m4a...)"""
    x, sr = decode(path, offset, nf / fps + 0.5)
    spec, fr = _bands(x, sr, fps, nf)
    band = lambda a, b: spec[:, (fr >= a) & (fr < b)].sum(axis=1)
    sub = np.log1p(band(30, 120))
    onset = np.maximum(0, np.diff(sub, prepend=sub[0]))
    kick = _norm(onset, 99)
    bass_e = _norm(band(40, 250))
    mid = _norm(band(800, 4000))
    hat = _norm(np.maximum(0, np.diff(np.log1p(band(6000, 11000)), prepend=0)), 99)
    bb = spec[:, (fr >= 40) & (fr < 300)]
    cent = (bb * fr[(fr >= 40) & (fr < 300)]).sum(axis=1) / (bb.sum(axis=1) + 1e-9)
    lo, hi = np.percentile(cent, 5), np.percentile(cent, 95)
    pitch = np.clip((cent - lo) / (hi - lo + 1e-9), 0, 1)
    return {"kick": _smooth(kick), "bass": _smooth(bass_e, 0.85), "arp": _smooth(mid, 0.85),
            "hat": _smooth(hat), "bass_pitch": [round(float(v), 4) for v in np.convolve(pitch, np.ones(5) / 5, "same")]}


def detect_tempo(path, offset=0.0, seconds=40):
    """rough BPM and where the first beat is (seconds) - check by ear"""
    fps = 100
    x, sr = decode(path, offset, seconds)
    nf = int(len(x) / sr * fps)
    spec, fr = _bands(x, sr, fps, nf)
    e = np.log1p(spec[:, (fr >= 30) & (fr < 150)].sum(axis=1))
    on = np.maximum(0, np.diff(e, prepend=e[0]))
    on -= on.mean()
    ac = np.correlate(on, on, "full")[len(on) - 1:]
    best, bpm = -1e9, 120.0
    for b in np.arange(70, 180, 0.5):
        lag = 60 / b * fps
        sc = sum(np.interp(lag * k, np.arange(len(ac)), ac) for k in (1, 2, 4))
        if sc > best:
            best, bpm = sc, b
    period = 60 / bpm * fps
    phases = [sum(on[int(p + k * period)] for k in range(int((nf - p) / period))) for p in range(int(period))]
    first = int(np.argmax(phases)) / fps
    if first > 0.85 * period / fps:  # just before the next beat = really on beat 0
        first = max(0.0, first - period / fps)
    return round(float(bpm), 1), round(first + offset, 3)
