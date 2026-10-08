from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from greenlight_workflow.artifact_store import ArtifactStore, canonical_json, configuration_hash
from greenlight_workflow.config import Settings
from greenlight_workflow.scene_metadata import (
    SceneMetadataError,
    SceneMetadataRequest,
    SceneMetadataService,
)

REQUEST = SceneMetadataRequest(videoName="Product Demo Day (2026)", subtitles="Now open the queue.")
RESULT = {
    "title": "The speaker demos the review queue",
    "description": "The speaker walks through a live demo.",
    "tags": ["product demo", "live demo"],
}


def completion(text: object = RESULT) -> dict[str, object]:
    return {
        "status": "completed",
        "output": [{"content": [{"type": "output_text", "text": json.dumps(text)}]}],
    }


def settings(root: Path) -> Settings:
    return Settings(_env_file=None, work_root=root, openai_api_key=SecretStr("test-only"))


async def test_generation_is_grounded_and_cached_across_retries(tmp_path: Path) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=completion())

    transport = httpx.MockTransport(respond)
    service = SceneMetadataService(settings(tmp_path), transport=transport)
    results = await asyncio.gather(service.generate(REQUEST), service.generate(REQUEST))
    assert [result.model_dump() for result in results] == [RESULT, RESULT]
    # Also reuse the cache after a workflow process restart.
    restarted = SceneMetadataService(settings(tmp_path), transport=transport)
    assert (await restarted.generate(REQUEST)).model_dump() == RESULT
    assert len(requests) == 1
    payload = requests[0]
    assert payload["model"] == "gpt-5.6-luna"
    assert json.loads(payload["input"][1]["content"]) == REQUEST.model_dump()
    assert payload["text"]["format"]["strict"] is True
    assert payload["store"] is False
    assert "all three fields in English" in payload["input"][0]["content"]


@pytest.mark.parametrize(
    "body",
    [
        {"status": "incomplete", "output": []},
        {"status": "completed", "output": [{"content": [{"type": "refusal"}]}]},
        completion({"title": "x" * 101, "description": "Valid"}),
        completion({"title": "Valid", "description": "漢" * 1700}),
        completion({"title": "<invalid>", "description": "Valid"}),
        completion({**RESULT, "title": "資料を開く"}),
        completion({**RESULT, "description": "資料を開く"}),
        completion({**RESULT, "tags": ["資料"]}),
        completion({**RESULT, "tags": []}),
        completion({**RESULT, "tags": ["x" * 100] * 6}),
    ],
)
async def test_invalid_results_are_not_cached(tmp_path: Path, body: object) -> None:
    service = SceneMetadataService(
        settings(tmp_path), transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    )
    with pytest.raises(SceneMetadataError):
        await service.generate(REQUEST)
    assert await asyncio.to_thread(lambda: list(tmp_path.rglob("*.json"))) == []


async def test_api_errors_do_not_expose_provider_response(tmp_path: Path) -> None:
    service = SceneMetadataService(
        settings(tmp_path),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(401, text="private provider details")
        ),
    )
    with pytest.raises(SceneMetadataError, match="configured API credential") as error:
        await service.generate(REQUEST)
    assert "private" not in str(error.value)


async def test_missing_key_never_calls_provider(tmp_path: Path) -> None:
    config = settings(tmp_path)
    config.openai_api_key = SecretStr("")
    service = SceneMetadataService(config)
    with pytest.raises(SceneMetadataError, match="OPENAI_API_KEY"):
        await service.generate(REQUEST)


@pytest.mark.parametrize("subtitles", ["資料を開いてください。", "Ahora sirve el té."])
async def test_foreign_subtitles_generate_english_fields_without_reusing_legacy_cache(
    tmp_path: Path, subtitles: str
) -> None:
    request = SceneMetadataRequest(videoName="Product Demo Day (2026)", subtitles=subtitles)
    store = ArtifactStore(tmp_path)
    identity = {
        "model": "gpt-5.6-luna",
        "promptRevision": "scene-metadata-v1",
        **request.model_dump(),
    }
    legacy_path, _ = store.write_content_addressed(
        tmp_path / "scene-metadata" / configuration_hash(identity),
        canonical_json({"title": "資料", "description": "資料を開く"}),
        ".json",
    )
    calls = []

    def respond(message: httpx.Request) -> httpx.Response:
        payload = json.loads(message.content)
        calls.append(payload)
        assert json.loads(payload["input"][1]["content"])["subtitles"] == subtitles
        assert "all three fields in English" in payload["input"][0]["content"]
        assert payload["text"]["format"]["schema"]["required"] == ["title", "description", "tags"]
        return httpx.Response(200, json=completion())

    service = SceneMetadataService(settings(tmp_path), transport=httpx.MockTransport(respond))
    assert (await service.generate(request)).model_dump() == RESULT
    assert (await service.generate(request)).model_dump() == RESULT
    assert len(calls) == 1
    assert legacy_path.exists()
