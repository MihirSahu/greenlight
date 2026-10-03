from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from greenlight_workflow.transcribe_worker import transcribe
from greenlight_workflow.transcription_smoke import check_audio_decoder


def test_installed_whisper_decoder_accepts_synthetic_audio_without_loading_model() -> None:
    check_audio_decoder()


def test_transcript_timestamps_are_restored_to_the_source_timeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FakeWhisperModel:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def transcribe(self, *_args: object, **_kwargs: object) -> tuple[list[object], object]:
            word = SimpleNamespace(word=" hello", start=0.25, end=0.75, probability=0.9)
            segment = SimpleNamespace(
                start=0.2,
                end=0.8,
                text=" hello",
                words=[word],
            )
            info = SimpleNamespace(
                language="en",
                language_probability=0.99,
                duration=1.0,
                duration_after_vad=0.6,
            )
            return [segment], info

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=FakeWhisperModel),
    )
    audio_path = tmp_path / "analysis.wav"
    output_path = tmp_path / "transcript.json"
    audio_path.write_bytes(b"audio")

    transcribe(
        audio_path,
        output_path,
        model_name="test-model",
        language=None,
        device="cpu",
        compute_type="int8",
        beam_size=1,
        timeline_offset_ms=2500,
    )

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    summary = json.loads(capsys.readouterr().out)
    assert payload["schemaVersion"] == 2
    assert payload["timelineOffsetMs"] == 2500
    assert payload["segments"][0]["startMs"] == 2700
    assert payload["segments"][0]["endMs"] == 3300
    assert payload["words"][0]["startMs"] == 2750
    assert payload["words"][0]["endMs"] == 3250
    assert summary["timelineOffsetMs"] == 2500
