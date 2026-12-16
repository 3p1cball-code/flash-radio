"""Synthesise the station's odd little sound effects into hooks/sfx (needs numpy).

Everything is generated from oscillators and noise, so the files carry no third-party rights.
Run: python tools/make_sfx.py
"""
import wave
from pathlib import Path

import numpy as np

SR = 44100
OUT = Path(__file__).resolve().parent.parent / "hooks" / "sfx"
rng = np.random.default_rng(7)


def t(seconds):
    return np.arange(int(seconds * SR)) / SR


def tone(freq, seconds, shape="sine", partials=6):
    """freq may be a number or an array (sweeps); phase is integrated."""
    n = int(seconds * SR)
    f = np.broadcast_to(np.asarray(freq, dtype=float), (n,))
    phase = 2 * np.pi * np.cumsum(f) / SR
    if shape == "sine":
        return np.sin(phase)
    if shape == "square":
        return np.sign(np.sin(phase))
    # band-limited-ish saw / brass
    return sum(np.sin(k * phase) / k for k in range(1, partials + 1))


def env(seconds, attack=0.01, decay=None, release=0.05):
    x = t(seconds)
    e = np.minimum(1, x / max(attack, 1e-4))
    if decay:
        e *= np.exp(-x * decay)
    tail = np.clip((seconds - x) / release, 0, 1)
    return e * tail


def noise(seconds):
    return rng.uniform(-1, 1, int(seconds * SR))


def at(total, *parts):
    out = np.zeros(int(total * SR))
    for start, sig in parts:
        i = int(start * SR)
        out[i:i + len(sig)] += sig[: len(out) - i]
    return out


def highpass(x):
    return np.diff(x, prepend=0)


def lowpass(x, k=8):
    return np.convolve(x, np.ones(k) / k, mode="same")


def rimshot():
    tom = (tone(np.linspace(210, 140, int(.25 * SR)), .25) + .3 * noise(.25)) * env(.25, .002, 18)
    snare = (tone(190, .25) * .6 + noise(.25)) * env(.25, .001, 28)
    cymbal = highpass(highpass(noise(1.3))) * env(1.3, .002, 3.2) * .9
    return at(1.75, (0, tom), (.17, snare), (.34, cymbal))


def sad_trombone():
    notes = [(233.1, .42), (220.0, .42), (207.7, .42), (196.0, 1.3)]
    parts, start = [], 0
    for i, (f, d) in enumerate(notes):
        x = t(d)
        vib = 1 + (.012 * np.sin(2 * np.pi * 5.5 * x) * np.clip(x / .3, 0, 1) if i == 3 else 0)
        wah = .55 + .45 * np.sin(np.pi * np.clip(x / d, 0, 1)) ** .6
        parts.append((start, tone(f * vib, d, "saw", 8) * env(d, .04, None, .12) * wah))
        start += d
    return lowpass(at(start + .1, *parts), 4)


def boing():
    x = t(.9)
    f = 140 + 260 * (1 - np.exp(-9 * x)) + 55 * np.sin(2 * np.pi * 17 * x) * np.exp(-3 * x)
    return tone(f, .9, "saw", 3) * env(.9, .005, 3.5, .1)


def slide_whistle():
    x = t(.85)
    f = 600 * (3 ** (x / .85)) * (1 + .01 * np.sin(2 * np.pi * 7 * x))
    return (tone(f, .85) + .04 * lowpass(noise(.85), 3)) * env(.85, .06, None, .12)


def record_scratch():
    x = t(.6)
    speed = np.abs(np.sin(2 * np.pi * 2.6 * x + .4))
    grit = lowpass(noise(.6), 3) * (.4 + speed)
    zip_ = tone(250 + 1400 * speed, .6, "saw", 4) * .35
    return (grit + zip_) * env(.6, .005, 1.5, .05)


def modem():
    dtmf = [(697, 1209), (770, 1336), (852, 1477), (941, 1336), (770, 1209)]
    parts = [(i * .11, (tone(a, .08) + tone(b, .08)) * .5 * env(.08, .003, None, .01))
             for i, (a, b) in enumerate(dtmf)]
    s = .65
    parts.append((s, tone(2100, .45) * .5 * env(.45, .01)))
    x = t(.9)
    fsk = np.where(np.sin(2 * np.pi * 33 * x) > 0, 1270, 1070)
    parts.append((s + .5, (tone(fsk, .9) * .4 + .35 * highpass(noise(.9))) * env(.9, .01)))
    parts.append((s + 1.45, (highpass(noise(.5)) * .5 + tone(2400 + 300 * np.sin(2 * np.pi * 50 * t(.5)), .5) * .3) * env(.5, .01, 2)))
    return at(s + 2.0, *parts)


def robot():
    pitches = [880, 660, 990, 523, 784, 1175, 587]
    return at(.75, *[(i * .095, tone(f, .07, "square") * .45 * env(.07, .002, None, .01))
                     for i, f in enumerate(pitches)])


def cuckoo():
    def call(f):
        return tone(f, .26) * env(.26, .02, 4, .05) + .25 * tone(2 * f, .26) * env(.26, .02, 7, .05)
    return at(1.4, (0, call(784)), (.3, call(659)), (.72, call(784)), (1.02, call(659)))


def airhorn():
    def blast(d):
        x = t(d)
        f = 440 * (1 + .004 * np.sin(2 * np.pi * 9 * x))
        return (tone(f, d, "saw", 10) + tone(f * 1.26, d, "saw", 10) * .8 + tone(f * 1.498, d, "saw", 8) * .6) * env(d, .015, None, .06)
    return at(1.4, (0, blast(.22)), (.28, blast(.22)), (.56, blast(.8)))


def crickets():
    parts = []
    for g in range(4):
        for p in range(3):
            parts.append((g * .42 + p * .035 + rng.uniform(0, .02), tone(4600, .025) * env(.025, .004, None, .008) * .5))
    return at(1.75, *parts)


def tusch():
    chord = [261.6, 329.6, 392.0, 523.3]
    hit = sum(tone(f, 1.0, "saw", 7) for f in chord) * env(1.0, .012, 2.2, .2)
    pickup = sum(tone(f, .12, "saw", 7) for f in chord[:3]) * env(.12, .01, None, .02)
    return at(1.4, (0, pickup * .8), (.16, pickup * .8), (.32, hit))


def error_beep():
    return at(.65, (0, tone(880, .22) * env(.22, .005, None, .03)), (.28, tone(440, .34) * env(.34, .005, 2, .05)))


SOUNDS = {
    "rimshot": rimshot, "sad_trombone": sad_trombone, "boing": boing, "slide_whistle": slide_whistle,
    "record_scratch": record_scratch, "modem": modem, "robot": robot, "cuckoo": cuckoo,
    "airhorn": airhorn, "crickets": crickets, "tusch": tusch, "error": error_beep,
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, make in SOUNDS.items():
        x = make()
        x = x / max(1e-9, np.abs(x).max()) * 0.6
        rms = np.sqrt(np.mean(x ** 2))
        x *= min(1, 0.12 / rms)  # similar loudness, peaks stay below 0.6
        with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        print(f"{name:15} {len(x) / SR:4.2f} s")


if __name__ == "__main__":
    main()
