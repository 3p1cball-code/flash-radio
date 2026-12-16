"""Piper on the station host CPU. JSON lines in, mono PCM (22.05 kHz) out.

Argument: directory with the two voice models.
"""
import json
import sys

from piper_tts import PiperVoice, SynthesisConfig

base = sys.argv[1] if len(sys.argv) > 1 else "."
voices = [PiperVoice.load(f"{base}/de_DE-{name}.onnx") for name in ("kerstin-medium", "thorsten-high")]
lines = json.load(sys.stdin)
for i, line in enumerate(lines):
    station = i in (0, len(lines)-1)
    config = SynthesisConfig(length_scale=.91 if station else (.95 if i % 2 else .96),
                             noise_scale=.74 if station else .68, noise_w_scale=.84)
    for chunk in voices[i % 2].synthesize(line, syn_config=config):
        if chunk.sample_rate != 22050 or chunk.sample_channels != 1:
            raise ValueError("Unerwartetes Piper-Format")
        sys.stdout.buffer.write(chunk.audio_int16_bytes)
        sys.stdout.buffer.write(bytes(2 * 1900))
    sys.stdout.buffer.write(bytes(2 * 3600))
