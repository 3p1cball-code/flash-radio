"""Wird auf der Workstation über SSH ausgeführt. JSON rein, Mono-PCM raus."""
import json
import sys

from piper_tts import PiperVoice, SynthesisConfig

voices = [PiperVoice.load(f"de_DE-{name}.onnx") for name in ("kerstin-medium", "thorsten-high")]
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
