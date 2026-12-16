"""Runs on the station host with the Pocket TTS environment (CPU).

JSON in: {"items": [{"text", "voice"}]}, voices from the built-in catalog.
Out: one frame per item, struct "<II" (sample rate, byte count) followed by mono s16 PCM.
"""
import json
import os
import struct
import sys

out = os.fdopen(os.dup(1), "wb")
os.dup2(2, 1)  # library logging must never end up in the audio

from pocket_tts import TTSModel  # noqa: E402

job = json.load(sys.stdin)
model = TTSModel.load_model(language="german")
states = {v: model.get_state_for_audio_prompt(v) for v in {i["voice"] for i in job["items"]}}
for item in job["items"]:
    audio = model.generate_audio(states[item["voice"]], item["text"]).reshape(-1)
    pcm = (audio.clamp(-1, 1) * 32767).short().numpy().tobytes()
    out.write(struct.pack("<II", model.sample_rate, len(pcm)) + pcm)
out.flush()
