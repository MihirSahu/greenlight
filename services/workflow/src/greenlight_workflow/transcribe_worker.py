from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from .transcript_contract import TRANSCRIPT_ARTIFACT_SCHEMA_VERSION


def transcribe(
    audio_path: Path,
    output_path: Path,
    *,
    model_name: str,
    language: str | None,
    device: str,
    compute_type: str,
    beam_size: int,
    timeline_offset_ms: int,
) -> None:
    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found,import-untyped]
    except (ImportError, OSError) as error:
        raise RuntimeError(
            "faster-whisper could not load its native runtime. On Windows, install the "
            "Microsoft Visual C++ Redistributable required by CTranslate2."
        ) from error

    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    segments_iterator, info = model.transcribe(
        str(audio_path),
        language=language,
        beam_size=beam_size,
        vad_filter=True,
        word_timestamps=True,
    )
    words: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    for segment in segments_iterator:
        start_word_index = len(words)
        for word in segment.words or []:
            words.append(
                {
                    "index": len(words),
                    "text": word.word,
                    "startMs": round(word.start * 1000) + timeline_offset_ms,
                    "endMs": round(word.end * 1000) + timeline_offset_ms,
                    "probability": word.probability,
                }
            )
        segments.append(
            {
                "startMs": round(segment.start * 1000) + timeline_offset_ms,
                "endMs": round(segment.end * 1000) + timeline_offset_ms,
                "text": segment.text,
                "startWordIndex": start_word_index,
                "endWordIndex": len(words),
            }
        )

    payload = {
        "schemaVersion": TRANSCRIPT_ARTIFACT_SCHEMA_VERSION,
        "language": info.language,
        "languageProbability": info.language_probability,
        "durationMs": round(info.duration * 1000),
        "durationAfterVadMs": round(info.duration_after_vad * 1000),
        "model": model_name,
        "device": device,
        "computeType": compute_type,
        "timelineOffsetMs": timeline_offset_ms,
        "segments": segments,
        "words": words,
    }
    transcript_bytes = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    output_path.write_bytes(transcript_bytes)
    print(
        json.dumps(
            {
                "language": info.language,
                "durationMs": payload["durationMs"],
                "wordCount": len(words),
                "timelineOffsetMs": timeline_offset_ms,
                "checksum": hashlib.sha256(transcript_bytes).hexdigest(),
            },
            separators=(",", ":"),
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--language")
    parser.add_argument("--device", required=True)
    parser.add_argument("--compute-type", required=True)
    parser.add_argument("--beam-size", type=int, required=True)
    parser.add_argument("--timeline-offset-ms", type=int, required=True)
    arguments = parser.parse_args()
    transcribe(
        arguments.audio,
        arguments.output,
        model_name=arguments.model,
        language=arguments.language,
        device=arguments.device,
        compute_type=arguments.compute_type,
        beam_size=arguments.beam_size,
        timeline_offset_ms=arguments.timeline_offset_ms,
    )


if __name__ == "__main__":
    main()
