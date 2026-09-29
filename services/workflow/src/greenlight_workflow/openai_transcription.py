"""Whisper API transcription with bounded uploads and resumable chunk caching."""

from __future__ import annotations

import asyncio
import io
import json
import math
import wave
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

from .artifact_store import ArtifactPathError, ArtifactStore, canonical_json, sha256_bytes
from .http_retry import retry_after_seconds
from .logging import get_logger
from .transcript_contract import TRANSCRIPT_ARTIFACT_SCHEMA_VERSION
from .workflow_errors import WorkflowDeferredError, WorkflowUserActionRequiredError

OPENAI_TRANSCRIPT_CONTRACT_VERSION = 2
# Uploads are unchanged by transcript assembly fixes; keep billable responses reusable.
OPENAI_WHISPER_REQUEST_VERSION = 1
CHUNK_SECONDS = 600
CHUNK_PADDING_SECONDS = 1
SAMPLE_RATE = 16_000
MAX_UPLOAD_BYTES = 24_000_000
TIMESTAMP_BOUNDARY_TOLERANCE_SECONDS = 1.0


class OpenAIWhisperTranscriber:
    def __init__(
        self,
        api_key: str,
        store: ArtifactStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._store = store
        self._transport = transport
        self._log = get_logger().bind(component="openai_whisper_transcriber")

    async def transcribe(
        self,
        audio_path: Path,
        cache_root: Path,
        *,
        audio_checksum: str,
        language: str | None,
        timeline_offset_ms: int,
    ) -> dict[str, Any]:
        if not self._api_key:
            raise WorkflowUserActionRequiredError(
                "OPENAI_API_KEY is required for OpenAI Whisper transcription"
            )
        total_frames = await asyncio.to_thread(_audio_frames, audio_path)
        duration_ms = round(total_frames * 1000 / SAMPLE_RATE)
        words: list[dict[str, Any]] = []
        detected_language: str | None = None
        chunk_frames = CHUNK_SECONDS * SAMPLE_RATE
        padding_frames = CHUNK_PADDING_SECONDS * SAMPLE_RATE
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(600, connect=15), transport=self._transport
        ) as client:
            for core_start in range(0, total_frames, chunk_frames):
                core_end = min(core_start + chunk_frames, total_frames)
                start = max(0, core_start - padding_frames)
                end = min(total_frames, core_end + padding_frames)
                request_identity = {
                    "contractVersion": OPENAI_WHISPER_REQUEST_VERSION,
                    "audioChecksum": audio_checksum,
                    "model": "whisper-1",
                    "language": language,
                    "startFrame": start,
                    "frameCount": end - start,
                }
                chunk_duration = (end - start) / SAMPLE_RATE
                directory = cache_root / "chunks" / f"{core_start}-{core_end}"
                self._store.prepare(directory / ".check")
                response = await asyncio.to_thread(_cached_response, directory, request_identity)
                if response is None:
                    audio = await asyncio.to_thread(_read_chunk, audio_path, start, end - start)
                    response = await self._request(client, audio, language)
                    # Preserve a successful, billable response even when its word
                    # timings need inspection. A retry must not upload it again.
                    self._store.write_content_addressed(
                        directory,
                        canonical_json({"request": request_identity, "response": response}),
                        ".json",
                    )
                response = _normalize_response(
                    response,
                    chunk_duration,
                    core_start // SAMPLE_RATE,
                    self._log,
                )
                if detected_language is None:
                    detected_language = str(response["language"])
                chunk_words: list[dict[str, Any]] = []
                for word in response["words"]:
                    start_seconds = start / SAMPLE_RATE + float(word["start"])
                    end_seconds = min(
                        start / SAMPLE_RATE + float(word["end"]), total_frames / SAMPLE_RATE
                    )
                    chunk_words.append(
                        {
                            "text": word["word"],
                            "startMs": round(start_seconds * 1000) + timeline_offset_ms,
                            "endMs": round(end_seconds * 1000) + timeline_offset_ms,
                            "probability": None,
                        }
                    )
                chunk_words.sort(key=lambda word: (word["startMs"], word["endMs"]))
                words = (
                    _merge_chunk_words(
                        words,
                        chunk_words,
                        round(core_start * 1000 / SAMPLE_RATE) + timeline_offset_ms,
                    )
                    if core_start
                    else chunk_words
                )
        words.sort(key=lambda word: (word["startMs"], word["endMs"]))
        for index, word in enumerate(words):
            word["index"] = index
        segments = (
            [
                {
                    "startMs": words[0]["startMs"],
                    "endMs": words[-1]["endMs"],
                    "text": " ".join(word["text"].strip() for word in words),
                    "startWordIndex": 0,
                    "endWordIndex": len(words),
                }
            ]
            if words
            else []
        )
        return {
            "schemaVersion": TRANSCRIPT_ARTIFACT_SCHEMA_VERSION,
            "provider": "openai",
            "model": "whisper-1",
            "language": detected_language,
            "languageProbability": None,
            "durationMs": duration_ms,
            "durationAfterVadMs": duration_ms,
            "timelineOffsetMs": timeline_offset_ms,
            "segments": segments,
            "words": words,
        }

    async def _request(
        self, client: httpx.AsyncClient, audio: bytes, language: str | None
    ) -> dict[str, Any]:
        if len(audio) > MAX_UPLOAD_BYTES:
            raise WorkflowUserActionRequiredError("A Whisper audio chunk exceeds the upload limit")
        data = {
            "model": "whisper-1",
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
            "temperature": "0",
        }
        if language:
            data["language"] = language
        try:
            response = await client.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"authorization": f"Bearer {self._api_key}"},
                data=data,
                files={"file": ("audio.wav", audio, "audio/wav")},
            )
        except httpx.HTTPError as error:
            raise WorkflowDeferredError("Whisper transcription connection failed", 5) from error
        if response.status_code in {401, 403}:
            raise WorkflowUserActionRequiredError(
                "OpenAI rejected the configured transcription API credential"
            )
        if response.status_code in {408, 409, 429} or response.status_code >= 500:
            raise WorkflowDeferredError(
                f"Whisper transcription temporarily failed with status {response.status_code}",
                retry_after_seconds(response.headers) or 5,
            )
        if response.status_code >= 400:
            raise WorkflowUserActionRequiredError(
                f"OpenAI rejected the Whisper transcription request with status "
                f"{response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise WorkflowUserActionRequiredError("Whisper returned invalid JSON") from error
        if not isinstance(payload, dict):
            raise WorkflowUserActionRequiredError("Whisper returned an invalid transcription")
        return payload


def _midpoint(word: Mapping[str, Any]) -> float:
    return (float(word["startMs"]) + float(word["endMs"])) / 2


def _word_key(word: Mapping[str, Any]) -> str:
    return "".join(character for character in str(word["text"]).casefold() if character.isalnum())


def _merge_chunk_words(
    previous: list[dict[str, Any]], current: list[dict[str, Any]], boundary_ms: int
) -> list[dict[str, Any]]:
    """Join at one aligned word, allowing timestamp jitter without collapsing repeats."""
    padding_ms = CHUNK_PADDING_SECONDS * 1000
    left = [
        (i, word)
        for i, word in enumerate(previous)
        if abs(_midpoint(word) - boundary_ms) <= padding_ms
    ]
    right = [
        (i, word)
        for i, word in enumerate(current)
        if abs(_midpoint(word) - boundary_ms) <= padding_ms
    ]
    # Prefer the most matching words, then the smallest timestamp displacement.
    # Monotonic, one-to-one alignment preserves phrases such as "very very good".
    scores = [[(0, 0.0) for _ in range(len(right) + 1)] for _ in range(len(left) + 1)]
    actions: dict[tuple[int, int], str] = {}
    for i in range(len(left) - 1, -1, -1):
        for j in range(len(right) - 1, -1, -1):
            score, action = max((scores[i + 1][j], "left"), (scores[i][j + 1], "right"))
            left_word, right_word = left[i][1], right[j][1]
            displacement = abs(_midpoint(left_word) - _midpoint(right_word))
            if (
                _word_key(left_word)
                and _word_key(left_word) == _word_key(right_word)
                and displacement <= 250
            ):
                matches, distance = scores[i + 1][j + 1]
                candidate = (matches + 1, distance - displacement)
                if candidate >= score:
                    score, action = candidate, "match"
            scores[i][j] = score
            actions[i, j] = action
    matches_at_boundary: list[tuple[int, int]] = []
    i = j = 0
    while i < len(left) and j < len(right):
        action = actions[i, j]
        if action == "match":
            matches_at_boundary.append((left[i][0], right[j][0]))
            i += 1
            j += 1
        elif action == "left":
            i += 1
        else:
            j += 1
    if matches_at_boundary:
        left_index, right_index = min(
            matches_at_boundary,
            key=lambda pair: abs(
                (_midpoint(previous[pair[0]]) + _midpoint(current[pair[1]])) / 2 - boundary_ms
            ),
        )
        return previous[:left_index] + current[right_index:]
    # Silence or differing recognition can leave no shared word to align on.
    return [word for word in previous if _midpoint(word) < boundary_ms] + [
        word for word in current if _midpoint(word) >= boundary_ms
    ]


def _audio_frames(path: Path) -> int:
    with wave.open(str(path), "rb") as audio:
        if (
            audio.getnchannels() != 1
            or audio.getsampwidth() != 2
            or audio.getframerate() != SAMPLE_RATE
            or audio.getnframes() <= 0
        ):
            raise WorkflowUserActionRequiredError(
                "Whisper requires prepared mono 16 kHz PCM analysis audio"
            )
        return audio.getnframes()


def _read_chunk(path: Path, start: int, frame_count: int) -> bytes:
    with wave.open(str(path), "rb") as audio:
        audio.setpos(start)
        pcm = audio.readframes(frame_count)
    if len(pcm) != frame_count * 2:
        raise WorkflowUserActionRequiredError("The prepared analysis audio is truncated")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as chunk:
        chunk.setnchannels(1)
        chunk.setsampwidth(2)
        chunk.setframerate(SAMPLE_RATE)
        chunk.writeframes(pcm)
    return buffer.getvalue()


def _normalize_response(
    payload: Mapping[str, Any],
    chunk_duration: float,
    chunk_start_seconds: int,
    log: Any,
) -> dict[str, Any]:
    language = payload.get("language")
    raw_words = payload.get("words")
    if not isinstance(language, str) or not language.strip() or not isinstance(raw_words, list):
        raise WorkflowUserActionRequiredError(
            f"Whisper returned an invalid timestamped transcript for chunk at "
            f"{chunk_start_seconds}s; the API response was cached"
        )
    words: list[dict[str, Any]] = []
    invalid_reasons: dict[str, int] = {}

    def reject(reason: str) -> None:
        invalid_reasons[reason] = invalid_reasons.get(reason, 0) + 1

    reordered = 0
    adjusted = 0
    previous_start = -1.0
    for word in raw_words:
        if not isinstance(word, Mapping) or not isinstance(word.get("word"), str):
            reject("missing_word")
            continue
        if not word["word"].strip():
            reject("blank_word")
            continue
        start, end = word.get("start"), word.get("end")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, (int, float))
            or not isinstance(end, (int, float))
        ):
            reject("non_numeric_time")
            continue
        try:
            start_seconds, end_seconds = float(start), float(end)
        except OverflowError:
            reject("non_finite_time")
            continue
        if not math.isfinite(start_seconds) or not math.isfinite(end_seconds):
            reject("non_finite_time")
            continue
        if end_seconds < start_seconds:
            reject("reversed_time")
            continue
        if (
            start_seconds < -TIMESTAMP_BOUNDARY_TOLERANCE_SECONDS
            or end_seconds > chunk_duration + TIMESTAMP_BOUNDARY_TOLERANCE_SECONDS
            or end_seconds < 0
            or start_seconds > chunk_duration + TIMESTAMP_BOUNDARY_TOLERANCE_SECONDS
        ):
            reject("outside_audio")
            continue
        if start_seconds < previous_start:
            reordered += 1
        previous_start = start_seconds
        bounded_start = min(chunk_duration, max(0.0, start_seconds))
        bounded_end = min(chunk_duration, end_seconds)
        if bounded_end < bounded_start:
            reject("zero_span")
            continue
        if bounded_start != start_seconds or bounded_end != end_seconds:
            adjusted += 1
        words.append({"word": word["word"], "start": bounded_start, "end": bounded_end})
    invalid = sum(invalid_reasons.values())
    if invalid or reordered or adjusted:
        log.warning(
            "whisper_word_timestamps_adjusted",
            chunk_start_seconds=chunk_start_seconds,
            total_words=len(raw_words),
            invalid_words=invalid,
            invalid_reasons=invalid_reasons,
            reordered_words=reordered,
            bounded_words=adjusted,
        )
    if (not words and (raw_words or str(payload.get("text", "")).strip())) or (
        invalid >= 3 and invalid * 10 > len(raw_words)
    ):
        reasons = ", ".join(f"{key}={value}" for key, value in sorted(invalid_reasons.items()))
        raise WorkflowUserActionRequiredError(
            f"Whisper returned unusable word timestamps for chunk at "
            f"{chunk_start_seconds}s ({invalid} invalid of {len(raw_words)}; "
            f"{reasons or 'no words'}); "
            "the API response was cached"
        )
    return {**payload, "words": words}


def _cached_response(directory: Path, request_identity: Mapping[str, Any]) -> dict[str, Any] | None:
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink():
            raise ArtifactPathError("Whisper cache files cannot be symbolic links")
        content = path.read_bytes()
        if sha256_bytes(content) != path.stem:
            continue
        try:
            entry = json.loads(content)
            if not isinstance(entry, dict) or entry.get("request") != request_identity:
                continue
            response = entry.get("response")
            if not isinstance(response, dict):
                continue
        except ValueError:
            continue
        return response
    return None
