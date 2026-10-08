from __future__ import annotations

import hashlib
import importlib.metadata
from typing import Any

import httpx
import pytest

from greenlight_workflow import selection as selection_module
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import SourceValidationError
from greenlight_workflow.selection import (
    SELECTION_PROCESSOR_CONTRACT_VERSION,
    AnalysisRetryableError,
    OpenAISelectionClient,
    SelectionConfig,
    _render_config,
    _response_output_text,
    _responses_request,
    align_boundaries,
    build_transcript_chunks,
    evaluate_candidates,
    selection_config,
    validate_and_deduplicate,
)


def words(count: int, *, step_ms: int = 1_000) -> list[dict[str, Any]]:
    return [
        {
            "index": index,
            "text": f"word{index}" + ("." if index % 20 == 19 else ""),
            "startMs": index * step_ms,
            "endMs": index * step_ms + 700,
        }
        for index in range(count)
    ]


def config(**overrides: Any) -> SelectionConfig:
    values: dict[str, Any] = {
        "provider": "openai",
        "model": "gpt-5.6-luna",
        "prompt_revision": "clip-selection-v1",
        "chunk_size_words": 100,
        "chunk_overlap_words": 20,
        "min_duration_ms": 5_000,
        "max_duration_ms": 90_000,
        "silence_gap_ms": 700,
        "boundary_window_words": 0,
        "overlap_threshold": 0.85,
        "warning_threshold": 50,
        "hard_ceiling": 200,
    }
    values.update(overrides)
    return SelectionConfig(**values)


def test_chunking_is_ordered_and_overlapping_without_losing_tail() -> None:
    chunks = build_transcript_chunks(words(250), chunk_size=100, overlap=20)

    assert [(chunk["startWordIndex"], chunk["endWordIndex"]) for chunk in chunks] == [
        (0, 100),
        (80, 180),
        (160, 250),
    ]
    assert chunks[1]["text"].startswith("[80] word80")


def test_structured_output_request_uses_global_indices_and_strict_schema() -> None:
    chunk = build_transcript_chunks(words(12), chunk_size=20, overlap=2)[0]
    request = _responses_request("gpt-5.6-luna", "clip-selection-v1", chunk)

    assert request["reasoning"] == {"effort": "low"}
    assert request["store"] is False
    assert request["text"]["format"]["strict"] is True
    assert "[0] word0" in request["input"][1]["content"]


def test_response_parser_reads_responses_api_output_text() -> None:
    text = _response_output_text(
        {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"candidates":[]}'}],
                }
            ]
        }
    )

    assert text == '{"candidates":[]}'


def test_boundary_alignment_uses_sentence_edges() -> None:
    transcript = words(40)

    assert align_boundaries(
        transcript,
        22,
        35,
        window=5,
        silence_gap_ms=5_000,
    ) == (20, 40)


def test_validation_deduplicates_near_identical_spans_but_preserves_distinct_overlap() -> None:
    transcript = words(100)
    proposals = [
        {
            "startWordIndex": 10,
            "endWordIndex": 40,
            "chunkStartWordIndex": 0,
            "chunkEndWordIndex": 100,
            "selectionReason": "complete explanation",
            "hook": "first",
            "topicalTags": ["Topic"],
            "chunkOrdinal": 0,
            "rawResponseArtifactPath": "one.json",
        },
        {
            "startWordIndex": 11,
            "endWordIndex": 40,
            "chunkStartWordIndex": 0,
            "chunkEndWordIndex": 100,
            "selectionReason": "duplicate",
            "hook": "duplicate",
            "topicalTags": [],
            "chunkOrdinal": 1,
            "rawResponseArtifactPath": "two.json",
        },
        {
            "startWordIndex": 30,
            "endWordIndex": 60,
            "chunkStartWordIndex": 0,
            "chunkEndWordIndex": 100,
            "selectionReason": "different story",
            "hook": "second",
            "topicalTags": [],
            "chunkOrdinal": 1,
            "rawResponseArtifactPath": "two.json",
        },
    ]

    candidates = validate_and_deduplicate(proposals, transcript, config())

    assert [(item["startWordIndex"], item["endWordIndex"]) for item in candidates] == [
        (10, 40),
        (30, 60),
    ]
    assert [item["ordinal"] for item in candidates] == [0, 1]
    assert candidates[0]["topicalTags"] == ["topic"]


def test_validation_preserves_a_short_clip_nested_inside_a_distinct_long_clip() -> None:
    transcript = words(120)
    proposals = [
        {
            "startWordIndex": 10,
            "endWordIndex": 30,
            "chunkStartWordIndex": 0,
            "chunkEndWordIndex": 120,
            "selectionReason": "concise insight",
            "hook": "short",
            "topicalTags": [],
        },
        {
            "startWordIndex": 5,
            "endWordIndex": 90,
            "chunkStartWordIndex": 0,
            "chunkEndWordIndex": 120,
            "selectionReason": "complete extended story",
            "hook": "long",
            "topicalTags": [],
        },
    ]

    candidates = validate_and_deduplicate(proposals, transcript, config())

    assert [(item["startWordIndex"], item["endWordIndex"]) for item in candidates] == [
        (5, 90),
        (10, 30),
    ]


def test_validation_rejects_spans_outside_the_primary_video_timeline() -> None:
    transcript = words(40)
    proposal = {
        "startWordIndex": 0,
        "endWordIndex": 20,
        "chunkStartWordIndex": 0,
        "chunkEndWordIndex": 40,
        "selectionReason": "audio lead-in",
        "hook": "before video",
        "topicalTags": [],
    }

    candidates, decisions = evaluate_candidates(
        [proposal],
        transcript,
        config(),
        video_timeline_range_ms=(5_000, 40_000),
    )

    assert candidates == []
    assert decisions[0]["reason"] == "outside_primary_video_timeline"


def test_selection_defaults_are_materialized_from_settings() -> None:
    settings = Settings(selection_model="gpt-5.6-terra", candidate_hard_ceiling=300)

    result = selection_config({"clipPolicyVersion": 2}, settings)

    assert result.model == "gpt-5.6-terra"
    assert result.hard_ceiling == 300
    assert result.as_dict()["processorContractVersion"] == (
        SELECTION_PROCESSOR_CONTRACT_VERSION
    )


def test_metadata_policy_and_model_are_frozen_only_for_new_runs() -> None:
    settings = Settings(metadata_model="changed-model")
    legacy = _render_config({}, settings)
    assert "metadataPolicyVersion" not in legacy
    assert "metadataModel" not in legacy
    current = _render_config(
        {"metadataPolicyVersion": 1, "metadataModel": "frozen-model"}, settings
    )
    assert current["metadataPolicyVersion"] == 1
    assert current["metadataModel"] == "frozen-model"


def test_face_model_identity_is_frozen_in_render_configuration(tmp_path) -> None:
    model = tmp_path / "face-detector.tflite"
    model.write_bytes(b"immutable-model")
    settings = Settings(
        framing_mode="single_face_tracking",
        mediapipe_face_detector_model=model,
    )

    result = _render_config({"clipPolicyVersion": 2}, settings)

    assert result["faceDetectorModelChecksum"] == hashlib.sha256(
        b"immutable-model"
    ).hexdigest()
    assert result["mediaPipeVersion"] == importlib.metadata.version("mediapipe")


@pytest.mark.asyncio
async def test_permanent_openai_request_error_is_not_retried(monkeypatch) -> None:
    request_count = 0

    class FakeClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def post(self, url: str, **_kwargs: object) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            return httpx.Response(400, request=httpx.Request("POST", url))

    monkeypatch.setattr(selection_module.httpx, "AsyncClient", FakeClient)

    with pytest.raises(SourceValidationError, match="permanently rejected"):
        await OpenAISelectionClient("test-key").select(
            model="invalid-model",
            prompt_revision="test",
            chunk={"text": "[0] hello"},
        )

    assert request_count == 1


@pytest.mark.asyncio
async def test_openai_retry_after_releases_execution_for_long_cooldown(monkeypatch) -> None:
    request_count = 0

    class FakeClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def post(self, url: str, **_kwargs: object) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            return httpx.Response(
                429,
                headers={"retry-after": "30"},
                request=httpx.Request("POST", url),
            )

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(selection_module.httpx, "AsyncClient", FakeClient)

    with pytest.raises(AnalysisRetryableError) as raised:
        await OpenAISelectionClient("test-key").select(
            model="gpt-5.6-luna",
            prompt_revision="test",
            chunk={"text": "[0] hello"},
        )

    assert raised.value.retry_after_seconds == 30
    assert request_count == 1
