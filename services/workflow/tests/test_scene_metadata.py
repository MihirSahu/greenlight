from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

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


@pytest.mark.parametrize(
    "body",
    [
        {"status": "incomplete", "output": []},
        {"status": "completed", "output": [{"content": [{"type": "refusal"}]}]},
        completion({"title": "x" * 101, "description": "Valid"}),
        completion({"title": "Valid", "description": "漢" * 1700}),
        completion({"title": "<invalid>", "description": "Valid"}),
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
