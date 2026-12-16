"""Runs on the workstation over SSH (system python3, no packages).

JSON in: {"url": audio.cpp server, "items": [{"text", "voice", "seed"}]}.
Out: one frame per item, struct "<II" (sample rate, byte count) followed by mono s16 PCM.
Fish S2 Pro needs about 7 GB VRAM: the station stops ACE Music before calling this.
"""
import io
import json
import struct
import sys
import urllib.request
import wave

job = json.load(sys.stdin)
for item in job["items"]:
    body = {"model": "fish", "input": item["text"], "voice": item["voice"], "seed": item["seed"]}
    req = urllib.request.Request(job["url"].rstrip("/") + "/v1/audio/speech", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        data = r.read()
    with wave.open(io.BytesIO(data)) as w:
        if (w.getnchannels(), w.getsampwidth()) != (1, 2):
            raise ValueError("Unexpected Fish format")
        pcm = w.readframes(w.getnframes())
        sys.stdout.buffer.write(struct.pack("<II", w.getframerate(), len(pcm)) + pcm)
    sys.stdout.buffer.flush()
