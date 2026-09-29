from __future__ import annotations

import asyncio
import io
import json
import wave
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import httpx
import pytest

import greenlight_workflow.openai_transcription as transcription_module
from greenlight_workflow.artifact_store import ArtifactStore
from greenlight_workflow.openai_transcription import (
    MAX_UPLOAD_BYTES,
    SAMPLE_RATE,
    OpenAIWhisperTranscriber,
)
from greenlight_workflow.workflow_errors import (
    WorkflowDeferredError,
    WorkflowUserActionRequiredError,
)


def write_audio(path: Path, seconds: int) -> None:
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(SAMPLE_RATE)
        audio.writeframes(b"\x00\x00" * SAMPLE_RATE * seconds)


def response(words: list[tuple[str, float, float]]) -> dict[str, Any]:
    return {
        "language": "english",
        "text": " ".join(word[0] for word in words),
        "words": [{"word": text, "start": start, "end": end} for text, start, end in words],
    }


def uploaded_audio(request: httpx.Request) -> bytes:
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode() + request.content
    )
    return next(
        part.get_payload(decode=True)
        for part in message.iter_parts()
        if part.get_param("name", header="content-disposition") == "file"
    )


@pytest.mark.asyncio
async def test_whisper_uploads_bounded_audio_and_reuses_cached_responses(tmp_path: Path) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 602)
    requests: list[httpx.Request] = []
    frame_counts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url == "https://api.openai.com/v1/audio/transcriptions"
        assert request.headers["authorization"] == "Bearer test-key"
        assert b"\r\n\r\nwhisper-1\r\n" in request.content
        assert b"\r\n\r\nverbose_json\r\n" in request.content
        assert b'name="timestamp_granularities[]"' in request.content
        assert b"\r\n\r\nen\r\n" in request.content
        data = uploaded_audio(request)
        assert len(data) < MAX_UPLOAD_BYTES
        with wave.open(io.BytesIO(data), "rb") as audio:
            frame_counts.append(audio.getnframes())
        return httpx.Response(200, json=response([("Hello", 0.1, 0.5)]))

    transcriber = OpenAIWhisperTranscriber(
        "test-key", ArtifactStore(tmp_path / "work"), transport=httpx.MockTransport(handler)
    )
    for _ in range(2):
        result = await transcriber.transcribe(
            audio_path,
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language="en",
            timeline_offset_ms=2500,
        )
        assert result["durationMs"] == 602_000
        assert result["timelineOffsetMs"] == 2500
        assert result["words"][0]["startMs"] == 2600
        assert result["provider"] == "openai"
    assert len(requests) == 2
    assert frame_counts == [601 * SAMPLE_RATE, 3 * SAMPLE_RATE]


@pytest.mark.asyncio
async def test_chunk_padding_preserves_timestamps_without_duplicate_boundary_words(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transcription_module, "CHUNK_SECONDS", 2)
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 5)
    responses = iter(
        [
            response([("First", 0.1, 0.5), ("boundary", 1.8, 2.2)]),
            response([("boundary", 0.8, 1.2), ("end", 2.7, 3.1)]),
            response([("end", 0.7, 1.1), ("last", 1.2, 1.5)]),
        ]
    )
    transcriber = OpenAIWhisperTranscriber(
        "test-key",
        ArtifactStore(tmp_path / "work"),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=next(responses))),
    )
    result = await transcriber.transcribe(
        audio_path,
        tmp_path / "work" / "cache",
        audio_checksum="a" * 64,
        language=None,
        timeline_offset_ms=2500,
    )
    assert [word["text"] for word in result["words"]] == ["First", "boundary", "end", "last"]
    assert [word["index"] for word in result["words"]] == [0, 1, 2, 3]
    assert result["words"][1]["startMs"] == 4300
    assert result["words"][-1]["endMs"] == 7000
    assert result["segments"][0]["endWordIndex"] == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("jitter", [-0.02, 0.02])
async def test_chunk_boundary_timestamp_jitter_keeps_one_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jitter: float
) -> None:
    monkeypatch.setattr(transcription_module, "CHUNK_SECONDS", 2)
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 4)
    responses = iter(
        [
            response([("first", 0.1, 0.4), ("boundary", 1.8 - jitter, 2.2 - jitter)]),
            response([("Boundary,", 0.8 + jitter, 1.2 + jitter), ("last", 2.0, 2.4)]),
        ]
    )
    requests = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, json=next(responses))

    transcriber = OpenAIWhisperTranscriber(
        "test-key", ArtifactStore(tmp_path / "work"), transport=httpx.MockTransport(handler)
    )
    # Assembly remains deterministic on retry and reuses the original API responses.
    for _ in range(2):
        result = await transcriber.transcribe(
            audio_path,
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language=None,
            timeline_offset_ms=2500,
        )
        assert [word["text"] for word in result["words"]] == ["first", "Boundary,", "last"]
        assert [word["index"] for word in result["words"]] == [0, 1, 2]
        assert result["words"][1]["startMs"] == round((1.8 + jitter) * 1000) + 2500
    assert requests == 2


def test_boundary_alignment_preserves_genuine_repetitions() -> None:
    def word(text: str, start: int, end: int) -> dict[str, Any]:
        return {"text": text, "startMs": start, "endMs": end}

    previous = [word("very", 1750, 1910), word("very", 1950, 2110), word("good", 2200, 2350)]
    current = [word("Very", 1770, 1930), word("very", 1930, 2090), word("good.", 2220, 2370)]
    result = transcription_module._merge_chunk_words(previous, current, 2000)
    assert [item["text"].lower().strip(".") for item in result] == ["very", "very", "good"]


def test_boundary_without_shared_words_uses_core_regions() -> None:
    previous = [{"text": "before", "startMs": 100, "endMs": 200}]
    current = [{"text": "after", "startMs": 3000, "endMs": 3100}]
    assert transcription_module._merge_chunk_words(previous, current, 2000) == previous + current
    assert transcription_module._merge_chunk_words(previous, [], 2000) == previous
    assert transcription_module._merge_chunk_words([], current, 2000) == current


@pytest.mark.asyncio
async def test_retry_resumes_after_completed_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transcription_module, "CHUNK_SECONDS", 2)
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 4)
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return httpx.Response(429, headers={"retry-after": "23"})
        return httpx.Response(200, json=response([("word", 1.2, 1.5)]))

    transcriber = OpenAIWhisperTranscriber(
        "test-key", ArtifactStore(tmp_path / "work"), transport=httpx.MockTransport(handler)
    )
    arguments = dict(audio_checksum="a" * 64, language=None, timeline_offset_ms=0)
    with pytest.raises(WorkflowDeferredError) as raised:
        await transcriber.transcribe(audio_path, tmp_path / "work" / "cache", **arguments)
    assert raised.value.retry_after_seconds == 23
    result = await transcriber.transcribe(audio_path, tmp_path / "work" / "cache", **arguments)
    assert calls == 3
    assert len(result["words"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 413])
async def test_permanent_api_failures_require_operator_action(tmp_path: Path, status: int) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 1)
    transcriber = OpenAIWhisperTranscriber(
        "test-key",
        ArtifactStore(tmp_path / "work"),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(status, text="private upstream error")
        ),
    )
    with pytest.raises(WorkflowUserActionRequiredError) as raised:
        await transcriber.transcribe(
            audio_path,
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language=None,
            timeline_offset_ms=0,
        )
    assert "private upstream error" not in str(raised.value)
    assert not list((tmp_path / "work").rglob("*.json"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"language": "english", "text": "Hello", "words": []},
        response([("Hello", -2.0, 0.5)]),
        response([("Hello", 0.1, 30.0)]),
        response([("Hello", 0.9, 0.5)]),
        {"language": "english", "words": [{"word": "Hello", "start": True, "end": 0.5}]},
    ],
)
async def test_unusable_word_timestamps_are_cached_without_reupload(
    tmp_path: Path, payload: Any
) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 1)
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=payload)

    transcriber = OpenAIWhisperTranscriber(
        "test-key",
        ArtifactStore(tmp_path / "work"),
        transport=httpx.MockTransport(handler),
    )
    for _ in range(2):
        with pytest.raises(WorkflowUserActionRequiredError, match="chunk at 0s"):
            await transcriber.transcribe(
                audio_path,
                tmp_path / "work" / "cache",
                audio_checksum="a" * 64,
                language=None,
                timeline_offset_ms=0,
            )
    assert calls == 1
    assert len(list((tmp_path / "work").rglob("*.json"))) == 1


@pytest.mark.asyncio
async def test_anomalous_words_are_bounded_sorted_and_raw_response_is_reused(
    tmp_path: Path,
) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 1)
    calls = 0
    payload = response(
        [
            ("later", 0.5, 1.01),
            ("earlier", 0.1, 0.3),
            ("invalid", 4.0, 4.2),
        ]
    )

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=payload)

    transcriber = OpenAIWhisperTranscriber(
        "test-key", ArtifactStore(tmp_path / "work"), transport=httpx.MockTransport(handler)
    )
    for _ in range(2):
        result = await transcriber.transcribe(
            audio_path,
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language=None,
            timeline_offset_ms=0,
        )
        assert [word["text"] for word in result["words"]] == ["earlier", "later"]
        assert result["words"][-1]["endMs"] == 1000
    assert calls == 1
    cached = list((tmp_path / "work").rglob("*.json"))
    assert len(cached) == 1
    assert len(json.loads(cached[0].read_text())["response"]["words"]) == 3


@pytest.mark.asyncio
async def test_zero_duration_word_timestamps_are_preserved(tmp_path: Path) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 1)
    transcriber = OpenAIWhisperTranscriber(
        "test-key",
        ArtifactStore(tmp_path / "work"),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json=response([("zero", 0.2, 0.2), ("spoken", 0.3, 0.5)]),
            )
        ),
    )
    result = await transcriber.transcribe(
        audio_path,
        tmp_path / "work" / "cache",
        audio_checksum="a" * 64,
        language=None,
        timeline_offset_ms=0,
    )
    assert [(word["startMs"], word["endMs"]) for word in result["words"]] == [
        (200, 200),
        (300, 500),
    ]


@pytest.mark.asyncio
async def test_many_invalid_words_fail_with_specific_reason_and_cached_response(
    tmp_path: Path,
) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 1)
    payload = response(
        [
            ("valid", 0.1, 0.2),
            ("outside", 5.0, 5.1),
            ("reversed", 0.7, 0.5),
            ("outside", 2.5, 2.6),
        ]
    )
    transcriber = OpenAIWhisperTranscriber(
        "test-key",
        ArtifactStore(tmp_path / "work"),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
    )
    with pytest.raises(WorkflowUserActionRequiredError) as raised:
        await transcriber.transcribe(
            audio_path,
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language=None,
            timeline_offset_ms=0,
        )
    assert "outside_audio=2" in str(raised.value)
    assert "reversed_time=1" in str(raised.value)
    assert len(list((tmp_path / "work").rglob("*.json"))) == 1


@pytest.mark.asyncio
async def test_cancelled_upload_does_not_continue_or_cache(tmp_path: Path) -> None:
    audio_path = tmp_path / "audio.wav"
    write_audio(audio_path, 1)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(_: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return httpx.Response(200, json=response([]))

    transcriber = OpenAIWhisperTranscriber(
        "test-key", ArtifactStore(tmp_path / "work"), transport=httpx.MockTransport(handler)
    )
    task = asyncio.create_task(
        transcriber.transcribe(
            audio_path,
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language=None,
            timeline_offset_ms=0,
        )
    )
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert not list((tmp_path / "work").rglob("*.json"))


@pytest.mark.asyncio
async def test_missing_key_fails_before_audio_or_network_access(tmp_path: Path) -> None:
    transcriber = OpenAIWhisperTranscriber("", ArtifactStore(tmp_path / "work"))
    with pytest.raises(WorkflowUserActionRequiredError, match="OPENAI_API_KEY"):
        await transcriber.transcribe(
            tmp_path / "missing.wav",
            tmp_path / "work" / "cache",
            audio_checksum="a" * 64,
            language=None,
            timeline_offset_ms=0,
        )
