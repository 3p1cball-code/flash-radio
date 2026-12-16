"""Runs on the station host with the Pocket TTS environment (CPU).

JSON in: {"items": [{"text", "voice"}]}, voices from the built-in catalog. One mono WAV out.
"""
import io
import json
import os
import sys
import wave

wav_out = os.fdopen(os.dup(1), "wb")
os.dup2(2, 1)  # library logging must never end up in the audio

from pocket_tts import TTSModel  # noqa: E402

job = json.load(sys.stdin)
model = TTSModel.load_model(language="german")
states = {v: model.get_state_for_audio_prompt(v) for v in {i["voice"] for i in job["items"]}}
pcm = bytearray()
for item in job["items"]:
    audio = model.generate_audio(states[item["voice"]], item["text"]).reshape(-1)
    pcm += (audio.clamp(-1, 1) * 32767).short().numpy().tobytes()
    pcm += bytes(2 * int(model.sample_rate * 0.3))

buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(model.sample_rate)
    w.writeframes(bytes(pcm))
wav_out.write(buf.getvalue())
wav_out.flush()
