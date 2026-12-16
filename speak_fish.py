"""Runs on the workstation over SSH (system python3, no packages).

JSON in: {"url": audio.cpp server, "items": [{"text", "voice", "seed"}]}. One mono WAV out.
Fish S2 Pro needs about 7 GB VRAM: the station stops ACE Music before calling this.
"""
import io
import json
import sys
import urllib.request
import wave

job = json.load(sys.stdin)
params, frames = None, []
for item in job["items"]:
    body = {"model": "fish", "input": item["text"], "voice": item["voice"], "seed": item["seed"]}
    req = urllib.request.Request(job["url"].rstrip("/") + "/v1/audio/speech", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        data = r.read()
    with wave.open(io.BytesIO(data)) as w:
        p = (w.getnchannels(), w.getsampwidth(), w.getframerate())
        if params and p != params:
            raise ValueError(f"Unexpected Fish format {p}")
        params = p
        frames.append(w.readframes(w.getnframes()))
    frames.append(bytes(int(params[2] * 0.3) * params[0] * params[1]))

out = io.BytesIO()
with wave.open(out, "wb") as w:
    w.setnchannels(params[0])
    w.setsampwidth(params[1])
    w.setframerate(params[2])
    w.writeframes(b"".join(frames))
sys.stdout.buffer.write(out.getvalue())
