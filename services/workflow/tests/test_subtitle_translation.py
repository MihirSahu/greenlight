from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from anyio import Path as AsyncPath

from greenlight_workflow.artifact_store import ArtifactStore
from greenlight_workflow.rendering import build_ass_from_cues
from greenlight_workflow.subtitle_translation import SubtitleTranslator
from greenlight_workflow.workflow_errors import WorkflowDeferredError

CUES = [
    {"startMs": 1000, "endMs": 2500, "text": "待ってください"},
    {"startMs": 2600, "endMs": 4000, "text": "ここは危険です"},
]
TRANSLATED = {
    "language": "en",
    "cues": [{"id": 0, "text": "Please wait."}, {"id": 1, "text": "It's dangerous here."}],
}


def reply(value: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "status": "completed",
            "output": [{"content": [{"type": "output_text", "text": json.dumps(value)}]}],
        },
    )


async def test_english_translation_preserves_timing_and_reuses_validated_cache(
    tmp_path: Path,
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return reply(TRANSLATED)

    store = ArtifactStore(tmp_path)
    for _ in range(2):
        translator = SubtitleTranslator("test-key", store, transport=httpx.MockTransport(respond))
        result = await translator.translate(
            CUES, model="configured-model", transcript_checksum="a", source_language="japanese"
        )
        assert [cue["startMs"] for cue in result.cues] == [1000, 2600]
        assert [cue["endMs"] for cue in result.cues] == [2500, 4000]
        assert result.cues[0]["text"] == "Please wait."
    assert len(requests) == 1
    assert requests[0]["model"] == "configured-model"
    assert requests[0]["text"]["format"]["strict"] is True
    assert CUES[0]["text"] == "待ってください"
    ass = build_ass_from_cues(result.cues, clip_start_ms=1000, wrap=True)
    assert "Please wait." in ass and "待って" not in ass
    assert "Dialogue: 0,0:00:00.00,0:00:01.50" in ass
    assert "WrapStyle: 0" in ass
    for model, checksum in [("other-model", "a"), ("configured-model", "b")]:
        await translator.translate(
            CUES, model=model, transcript_checksum=checksum, source_language="japanese"
        )
    assert len(requests) == 3


@pytest.mark.parametrize(
    "value",
    [
        {"language": "en", "cues": []},
        {"language": "en", "cues": [{"id": 1, "text": "Wait"}, {"id": 0, "text": "Danger"}]},
        {"language": "ja", "cues": TRANSLATED["cues"]},
        {"language": "en", "cues": [{"id": 0, "text": "待って"}, {"id": 1, "text": "Danger"}]},
    ],
)
async def test_bad_translations_defer_without_saving_or_falling_back(tmp_path: Path, value) -> None:
    translator = SubtitleTranslator(
        "test", ArtifactStore(tmp_path), transport=httpx.MockTransport(lambda _: reply(value))
    )
    with pytest.raises(WorkflowDeferredError):
        await translator.translate(
            CUES, model="model", transcript_checksum="a", source_language="ja"
        )
    assert [p async for p in AsyncPath(tmp_path).rglob("*.json")] == []


async def test_provider_outage_obeys_retry_after(tmp_path: Path) -> None:
    translator = SubtitleTranslator(
        "test",
        ArtifactStore(tmp_path),
        transport=httpx.MockTransport(lambda _: httpx.Response(429, headers={"retry-after": "30"})),
    )
    with pytest.raises(WorkflowDeferredError) as error:
        await translator.translate(
            CUES, model="model", transcript_checksum="a", source_language="ja"
        )
    assert error.value.retry_after_seconds == 30


@pytest.mark.parametrize("language", ["en", "english", "eng", "en-US", None])
async def test_mixed_cues_with_english_source_hint_keep_timing_and_cache(
    tmp_path, language
) -> None:
    cues = [
        {"startMs": 0, "endMs": 1000, "text": "Hello, José!"},
        {"startMs": 1100, "endMs": 2500, "text": "No puedo encontrar mis notas."},
        {"startMs": 2600, "endMs": 4000, "text": "Please wait. Je ne comprends pas."},
    ]
    translated = ["Hello, José!", "I can't find my notes.", "Please wait. I don't understand."]
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return reply(
            {
                "language": "en",
                "cues": [{"id": i, "text": text} for i, text in enumerate(translated)],
            }
        )

    translator = SubtitleTranslator(
        "test", ArtifactStore(tmp_path), transport=httpx.MockTransport(respond)
    )
    for _ in range(2):
        result = await translator.translate(
            cues, model="test", transcript_checksum="mixed", source_language=language
        )
        assert result.cues == [
            {**cue, "text": text} for cue, text in zip(cues, translated, strict=True)
        ]
    assert len(requests) == 1
    assert json.loads(requests[0]["input"][1]["content"])["sourceLanguage"] == language
