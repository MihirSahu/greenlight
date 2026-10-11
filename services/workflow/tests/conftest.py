"""Keep unit tests independent of developer credentials and runtime settings."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from greenlight_workflow.config import Settings, get_settings

_settings_patch = pytest.StashKey[pytest.MonkeyPatch]()


def pytest_configure(config: pytest.Config) -> None:
    # Apply before collection: importing main also constructs its default app.
    # Individual tests may still opt into a temporary dotenv file or environment.
    patch = pytest.MonkeyPatch()
    config.stash[_settings_patch] = patch
    patch.setitem(Settings.model_config, "env_file", None)
    for name in tuple(os.environ):
        if name.lower() in Settings.model_fields:
            patch.delenv(name)
    get_settings.cache_clear()


def pytest_unconfigure(config: pytest.Config) -> None:
    patch = config.stash.get(_settings_patch, None)
    if patch is not None:
        patch.undo()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def clear_cached_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    # Runtime tests construct Settings without explicit media roots. Keep their
    # sample queues and scratch files away from a developer's live jobs.
    # Use a sibling of tmp_path: tests may explicitly use all of tmp_path as
    # WORK_ROOT, and source/work roots must never contain each other.
    roots = tmp_path_factory.mktemp("default-media")
    for name in ("SOURCE_ROOT", "WORK_ROOT", "OUTPUT_ROOT"):
        monkeypatch.setenv(name, str(roots / name.lower()))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
