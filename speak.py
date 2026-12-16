"""Piper on the station host CPU.

JSON in: [{"text", "voice": 0 Kerstin | 1 Thorsten, "station": bool}].
Out: one frame per item, struct "<II" (sample rate, byte count) followed by mono s16 PCM.
Argument: directory with the two voice models.
"""
import json
import struct
import sys

from piper_tts import PiperVoice, SynthesisConfig

base = sys.argv[1] if len(sys.argv) > 1 else "."
voices = [PiperVoice.load(f"{base}/de_DE-{name}.onnx") for name in ("kerstin-medium", "thorsten-high")]
for item in json.load(sys.stdin):
    station, who = item.get("station", False), item["voice"]
    config = SynthesisConfig(length_scale=.91 if station else (.95 if who else .96),
                             noise_scale=.74 if station else .68, noise_w_scale=.84)
    pcm = bytearray()
    for chunk in voices[who].synthesize(item["text"], syn_config=config):
        if chunk.sample_rate != 22050 or chunk.sample_channels != 1:
            raise ValueError("Unerwartetes Piper-Format")
        pcm += chunk.audio_int16_bytes + bytes(2 * 1900)
    sys.stdout.buffer.write(struct.pack("<II", 22050, len(pcm)) + pcm)
