"""Einmalige Produktion der Stationskennungen: uv run --with numpy --with scipy hooks.py"""
from pathlib import Path
import subprocess

import numpy as np
from scipy.signal import butter, sosfilt

SR = 48000
ROOT = Path(__file__).parent / "hooks"
# Position in Sechzehnteln, MIDI-Note, Länge. Das Ende jeder Phrase trägt die Auflösung.
THEMES = {
    "orbit": (138, (50, 45, 47, 43), [(0, 78, 3), (3, 81, 2), (6, 83, 4), (11, 81, 2),
                                    (14, 76, 2), (16, 78, 3), (19, 81, 2), (22, 83, 2),
                                    (24, 85, 2), (27, 86, 5)]),
    "disco": (124, (41, 43, 45, 48), [(0, 72, 2), (2, 76, 2), (5, 79, 2), (7, 81, 3),
                                    (12, 79, 1), (14, 76, 2), (16, 72, 2), (18, 76, 2),
                                    (21, 79, 2), (23, 81, 2), (26, 84, 5)]),
    "ticker": (150, (40, 40, 36, 38), [(0, 76, 2), (3, 76, 2), (6, 83, 3), (10, 79, 2),
                                      (12, 78, 3), (16, 76, 2), (19, 76, 2), (22, 83, 2),
                                      (25, 86, 2), (28, 88, 4)]),
    "glow": (114, (38, 45, 42, 40), [(0, 81, 2), (3, 80, 2), (5, 76, 4), (10, 73, 2),
                                    (12, 76, 3), (16, 81, 2), (19, 80, 2), (21, 76, 2),
                                    (24, 83, 3), (27, 81, 5)]),
}


def write(name, outro=False):
    bpm, roots, notes = THEMES[name]
    tick = 15/bpm
    lead = 0 if outro else 1.4
    steps = 16 if outro else 32
    out = np.zeros((int((lead + tick*steps + .62)*SR), 2))
    rng = np.random.default_rng(6868)

    def add(at, y, gain, pan=0):
        i = int((lead + at*tick)*SR)
        if i >= len(out):
            return
        y = y[:len(out)-i]
        out[i:i+len(y)] += gain*y[:, None]*np.sqrt([1-pan, 1+pan])

    def noise(t, freq):
        return sosfilt(butter(2, freq, 'highpass', fs=SR, output='sos'), rng.normal(size=t.size))

    def synth(at, midi, ticks, kind, gain, pan=0):
        dur = ticks*tick
        tail = .55 if kind in ('glow', 'pad') else .18
        t = np.arange(int(SR*(dur+tail)))/SR
        phase = 2*np.pi*440*2**((midi-69)/12)*t
        env = np.minimum(t/.006,1)*np.exp(-6*np.maximum(0,t-dur)/tail)
        if kind == 'bass':
            y = np.sin(phase)+.28*np.sin(phase*2)+.18*np.sin(phase*3)
            env *= np.exp(-3*t)
        elif kind == 'pad':
            y = np.sin(.997*phase)+.72*np.sin(1.003*phase)+.3*np.sin(2*phase)
            env *= np.minimum(1,t/.09)
        elif kind == 'orbit':
            y = sum(np.sin(phase*n*d)*np.exp(-t*(n-1)*1.6)/n
                    for n in range(1,10) for d in (.994,1,1.005))/3
            y += .42*np.sin(.5*phase)
        elif kind == 'disco':
            y = np.sin(phase + 2.4*np.exp(-11*t)*np.sin(2*phase))+.5*np.sin(phase*.5)
            env *= np.exp(-4*t)
        elif kind == 'ticker':
            y = np.sin(phase)+.36*np.sin(2*phase)+.44*np.sin(.5*phase)
            env *= .4+.6*np.exp(-20*t)
        else:
            y = np.sin(phase)+.48*np.sin(phase*3.01)*np.exp(-17*t)+.3*np.sin(.5*phase)
            env *= np.exp(-4*t)
        add(at,y*env,gain,pan)
        if kind == name:
            for delay, level, side in [(3,.21,.65),(6,.09,-.65)]:
                add(at+delay,y*env,gain*level,side)

    if lead:
        t = np.arange(int(SR*lead))/SR
        rise = (t/lead)**3
        add(-lead/tick, rise*(noise(t,2400)*.036 + .07*np.sin(2*np.pi*(155*t + 212*t*t))), 1)
    for i in range(steps):
        root = roots[(i//8)+(2 if outro else 0)]
        if i%8 == 0:
            minor = root == {"orbit":47,"disco":45,"ticker":40,"glow":42}[name]
            for j, semis in enumerate((0,3 if minor else 4,7,14)):
                synth(i,root+12+semis,7.5,'pad',.047,(-1)**j*.6)
        if i%4==0 or (name=='ticker' and i%8==6):
            t = np.arange(int(SR*.38))/SR
            add(i,np.sin(2*np.pi*(52*t-2.95*np.exp(-48*t)))*np.exp(-12*t),.6)
        if i%8==4:
            t = np.arange(int(SR*.22))/SR
            add(i,noise(t,1400)*np.exp(-20*t)*(.7+.3*np.cos(440*t)),.18)
        if i%2==0 or name in ('disco','ticker'):
            t = np.arange(int(SR*.18))/SR
            add(i,noise(t,7700)*np.exp(-(26 if i%4==2 else 95)*t),.059 if i%2==0 else .024,.3*(-1)**i)
        if i%4==2:
            synth(i,root-12 if root>45 else root,1.65,'bass',.34)
        if name=='disco' and i%8 in (1,7):
            synth(i,root+12,1,'bass',.22)
        if name=='orbit' and i%2:
            synth(i,root+12+(0,7,12,7)[(i//2)%4],.65,'glow',.085,.45)
    for at, pitch, length in notes:
        if outro and at<16:
            continue
        synth(at-(16 if outro else 0),pitch,length*.84,name,.32)
    out *= np.minimum(1,np.arange(len(out))[::-1]/(SR*.32))[:,None]
    out = np.tanh(out*1.35)
    path = ROOT / f"{name}-{'out' if outro else 'in'}.wav"
    subprocess.run(["ffmpeg","-v","error","-y","-f","f32le","-ar",str(SR),"-ac","2","-i","pipe:0",
                    "-af","loudnorm=I=-17:TP=-2:LRA=7","-ar",str(SR),str(path)],
                   input=out.astype('<f4').tobytes(), check=True)


if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True)
    for theme in THEMES:
        write(theme)
        write(theme, True)
    # B: nur die ersten 16 von 32 Sechzehnteln, inklusive kurzem Ausklang.
    for side, lead in (("in", 1.4), ("out", 0)):
        duration = lead + 4*60/124
        subprocess.run(["ffmpeg","-v","error","-y","-ss",str(1.4-lead),"-i",str(ROOT/"disco-in.wav"),
                        "-t",str(duration),"-af",f"afade=t=out:st={duration-.16}:d=0.16",
                        str(ROOT/f"disco-short-{side}.wav")],check=True)
