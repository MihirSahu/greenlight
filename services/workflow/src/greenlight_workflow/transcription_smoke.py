"""Check the installed Whisper audio decoder without downloading/loading a model."""

from __future__ import annotations

import io
import wave


def check_audio_decoder() -> None:
    from faster_whisper.audio import decode_audio  # type: ignore[import-untyped]

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16_000)
        audio.writeframes(b"\x00\x00" * 16_000)
    buffer.seek(0)
    samples = decode_audio(buffer, sampling_rate=16_000)
    if samples.shape != (16_000,) or samples.dtype.name != "float32":
        raise RuntimeError("Whisper could not decode the synthetic one-second WAV")


if __name__ == "__main__":
    check_audio_decoder()
    print("Whisper audio decoder smoke check passed (no model loaded).")
