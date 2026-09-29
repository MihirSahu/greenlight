from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from greenlight_workflow.config import (
    REPOSITORY_ROOT,
    Settings,
    is_loopback_authority,
    is_loopback_origin,
)


def test_loopback_allows_empty_internal_token() -> None:
    settings = Settings(
        workflow_host="127.0.0.1",
        workflow_service_token="",
    )
    assert settings.workflow_host == "127.0.0.1"


def test_non_loopback_requires_strong_internal_token() -> None:
    with pytest.raises(ValidationError, match="at least 24 characters"):
        Settings(workflow_host="0.0.0.0", workflow_service_token="short")


def test_non_loopback_rejects_example_token() -> None:
    with pytest.raises(ValidationError, match="non-placeholder"):
        Settings(
            workflow_host="0.0.0.0",
            workflow_service_token="replace-with-a-random-local-token",
        )


def test_checkpoint_schema_rejects_unsafe_identifier() -> None:
    with pytest.raises(ValidationError, match="PostgreSQL identifier"):
        Settings(langgraph_schema="langgraph; drop schema public")


def test_runtime_paths_must_be_distinct() -> None:
    with pytest.raises(ValidationError, match="must be distinct"):
        Settings(source_root=Path("./media"), work_root=Path("./media"))


def test_runtime_paths_must_not_be_nested() -> None:
    with pytest.raises(ValidationError, match="must not overlap"):
        Settings(source_root=Path("./media"), work_root=Path("./media/work"))


def test_relative_runtime_paths_resolve_from_repository_root() -> None:
    settings = Settings(
        source_root=Path("./test-sources"),
        work_root=Path("./test-work"),
        output_root=Path("./test-output"),
    )

    assert settings.source_root == REPOSITORY_ROOT / "test-sources"
    assert settings.work_root == REPOSITORY_ROOT / "test-work"
    assert settings.output_root == REPOSITORY_ROOT / "test-output"


def test_blank_whisper_language_enables_auto_detection() -> None:
    assert Settings(whisper_language="").whisper_language is None
    assert Settings(whisper_language="   ").whisper_language is None


def test_face_tracking_requires_an_explicit_detector_model(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="MEDIAPIPE_FACE_DETECTOR_MODEL"):
        Settings(framing_mode="single_face_tracking")

    model = tmp_path / "face-detector.tflite"
    model.write_bytes(b"model-placeholder")

    settings = Settings(
        framing_mode="single_face_tracking",
        mediapipe_face_detector_model=model,
    )

    assert settings.mediapipe_face_detector_model == model


def test_loopback_request_authorities_do_not_resolve_attacker_hostnames() -> None:
    assert is_loopback_authority("127.0.0.1:8000")
    assert is_loopback_authority("[::1]:8000")
    assert is_loopback_authority("localhost")
    assert not is_loopback_authority("attacker.example")
    assert not is_loopback_authority("localhost@attacker.example")


def test_browser_origins_must_also_be_loopback_when_present() -> None:
    assert is_loopback_origin(None)
    assert is_loopback_origin("http://localhost:3000")
    assert not is_loopback_origin("https://attacker.example")
    assert not is_loopback_origin("null")


def test_youtube_oauth_configuration_is_all_or_nothing() -> None:
    with pytest.raises(ValidationError, match="must be configured together"):
        Settings(youtube_client_id="client-only")

    encryption_key_only = Settings(youtube_credential_encryption_key="preprovisioned-key")
    assert (
        encryption_key_only.youtube_credential_encryption_key.get_secret_value()
        == "preprovisioned-key"
    )


def test_youtube_callback_must_remain_on_loopback() -> None:
    with pytest.raises(ValidationError, match="loopback HTTP URL"):
        Settings(youtube_oauth_redirect_uri="https://example.com/callback")


def test_youtube_upload_chunks_use_the_resumable_protocol_alignment() -> None:
    with pytest.raises(ValidationError, match="multiple of 256 KiB"):
        Settings(youtube_upload_chunk_size_bytes=300_000)


def test_runtime_secrets_can_be_loaded_from_protected_files(tmp_path: Path) -> None:
    token_file = tmp_path / "workflow-token"
    token_file.write_text("a-production-token-with-32-bytes", encoding="utf-8")
    database_file = tmp_path / "database-url"
    database_file.write_text(
        "postgresql://greenlight:secret@postgres:5432/greenlight\n",
        encoding="utf-8",
    )

    settings = Settings(
        workflow_host="0.0.0.0",
        workflow_service_token_file=token_file,
        database_url_file=database_file,
    )

    assert settings.workflow_service_token.get_secret_value() == (
        "a-production-token-with-32-bytes"
    )
    assert settings.database_url == "postgresql://greenlight:secret@postgres:5432/greenlight"


def test_secret_file_must_exist_and_contain_a_value(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="WORKFLOW_SERVICE_TOKEN_FILE cannot be read"):
        Settings(workflow_service_token_file=tmp_path / "missing")

    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="WORKFLOW_SERVICE_TOKEN_FILE cannot be empty"):
        Settings(workflow_service_token_file=empty)


def test_optional_integration_secret_files_may_be_blank(tmp_path: Path) -> None:
    empty = tmp_path / "optional-secret"
    empty.write_text("", encoding="utf-8")

    settings = Settings(
        openai_api_key_file=empty,
        youtube_client_secret_file=empty,
        youtube_credential_encryption_key_file=empty,
    )

    assert settings.openai_api_key.get_secret_value() == ""
    assert settings.youtube_client_secret.get_secret_value() == ""
