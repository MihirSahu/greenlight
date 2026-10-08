from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def is_loopback_host(host: str) -> bool:
    """Return whether a configured bind host is a loopback address."""

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.casefold() == "localhost"


def is_loopback_authority(authority: str | None) -> bool:
    """Validate an HTTP Host header without performing DNS resolution."""

    if not authority or any(character in authority for character in "\\/@\r\n\t "):
        return False
    try:
        parsed = urlsplit(f"//{authority}")
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.hostname is not None
        and parsed.username is None
        and parsed.password is None
        and parsed.path == ""
        and parsed.query == ""
        and parsed.fragment == ""
        and is_loopback_host(parsed.hostname)
    )


def is_loopback_origin(origin: str | None) -> bool:
    """Validate a browser Origin header for the tokenless local-only mode."""

    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and parsed.hostname is not None
        and parsed.username is None
        and parsed.password is None
        and parsed.path == ""
        and parsed.query == ""
        and parsed.fragment == ""
        and is_loopback_host(parsed.hostname)
    )


class Settings(BaseSettings):
    """Validated workflow-service configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=REPOSITORY_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    database_url: str = "postgresql://greenlight:greenlight@127.0.0.1:5432/greenlight"
    database_url_file: Path | None = None
    workflow_service_token: SecretStr = SecretStr("")
    workflow_service_token_file: Path | None = None
    workflow_host: str = "127.0.0.1"
    workflow_port: int = Field(default=8000, ge=1, le=65535)
    workflow_log_level: str = "INFO"
    workflow_executor_enabled: bool = True
    workflow_poll_interval_seconds: float = Field(default=2.0, ge=0.25, le=60)
    workflow_advisory_lock_key: int = Field(default=738_508_925)
    workflow_recursion_limit: int = Field(default=1_000, ge=100, le=10_000)
    langgraph_schema: str = "langgraph"
    source_root: Path = REPOSITORY_ROOT / "sources"
    work_root: Path = REPOSITORY_ROOT / "work"
    output_root: Path = REPOSITORY_ROOT / "output"
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    whisper_model: str = "large-v3"
    whisper_language: str | None = None
    whisper_device: str = "auto"
    whisper_compute_type: str = "default"
    whisper_beam_size: int = Field(default=5, ge=1, le=20)
    openai_api_key: SecretStr = SecretStr("")
    openai_api_key_file: Path | None = None
    metadata_model: str = "gpt-5.6-luna"
    selection_model: str = "gpt-5.6-luna"
    selection_prompt_revision: str = "clip-selection-v1"
    selection_chunk_size_words: int = Field(default=1_200, ge=200, le=10_000)
    selection_chunk_overlap_words: int = Field(default=200, ge=20, le=2_000)
    clip_min_duration_ms: int = Field(default=15_000, ge=1_000, le=300_000)
    clip_max_duration_ms: int = Field(default=180_000, ge=5_000, le=600_000)
    candidate_warning_threshold: int = Field(default=50, ge=1, le=10_000)
    candidate_hard_ceiling: int = Field(default=200, ge=1, le=100_000)
    selection_silence_gap_ms: int = Field(default=700, ge=100, le=10_000)
    selection_boundary_window_words: int = Field(default=12, ge=0, le=100)
    selection_overlap_threshold: float = Field(default=0.85, ge=0.5, le=1.0)
    framing_mode: str = "fit_blur"
    center_crop_scale: float = Field(default=0.75, ge=0.5, le=1)
    trailing_footage_ms: int = Field(default=1_500, ge=0, le=3_000)
    scene_flip_probability: int = Field(default=0, ge=0, le=100)
    audio_pitch_semitones: float = Field(default=0, ge=-3, le=3, multiple_of=0.5)
    overlay_color: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")
    overlay_opacity: int = Field(default=0, ge=0, le=50)
    color_filter: Literal["none", "warm", "cool", "vivid", "monochrome"] = "none"
    color_filter_strength: int = Field(default=100, ge=0, le=100)
    title_banner_enabled: bool = False
    cherbi_watermark_enabled: bool = False
    scene_threshold: float = Field(default=0.3, ge=0.01, le=1.0)
    face_sample_interval_ms: int = Field(default=500, ge=100, le=5_000)
    mediapipe_face_detector_model: Path | None = None
    youtube_client_id: str = ""
    youtube_client_secret: SecretStr = SecretStr("")
    youtube_client_secret_file: Path | None = None
    youtube_credential_encryption_key: SecretStr = SecretStr("")
    youtube_credential_encryption_key_file: Path | None = None
    youtube_oauth_redirect_uri: str = "http://127.0.0.1:3000/api/youtube/oauth/callback"
    youtube_processing_poll_seconds: int = Field(default=30, ge=5, le=600)
    youtube_upload_chunk_size_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=256 * 1024,
        le=64 * 1024 * 1024,
    )
    artifact_cleanup_enabled: bool = False
    artifact_retention_days: int = Field(default=30, ge=1, le=3_650)
    artifact_cleanup_batch_size: int = Field(default=100, ge=1, le=1_000)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgres://")):
            raise ValueError("DATABASE_URL must be a PostgreSQL connection URL")
        return value

    @field_validator("langgraph_schema")
    @classmethod
    def validate_schema_name(cls, value: str) -> str:
        if not value or not value.replace("_", "a").isalnum() or value[0].isdigit():
            raise ValueError("LANGGRAPH_SCHEMA must be a simple PostgreSQL identifier")
        return value

    @field_validator("workflow_log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("WORKFLOW_LOG_LEVEL is invalid")
        return normalized

    @field_validator("whisper_language", mode="before")
    @classmethod
    def normalize_optional_language(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("mediapipe_face_detector_model", mode="before")
    @classmethod
    def normalize_optional_model_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, (str, Path)):
            path = Path(value).expanduser()
            return path if path.is_absolute() else REPOSITORY_ROOT / path
        return value

    @field_validator("source_root", "work_root", "output_root", mode="before")
    @classmethod
    def resolve_runtime_path(cls, value: object) -> object:
        if isinstance(value, (str, Path)):
            path = Path(value).expanduser()
            return path if path.is_absolute() else REPOSITORY_ROOT / path
        return value

    @field_validator(
        "database_url_file",
        "workflow_service_token_file",
        "openai_api_key_file",
        "youtube_client_secret_file",
        "youtube_credential_encryption_key_file",
        mode="before",
    )
    @classmethod
    def normalize_optional_secret_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def validate_network_security(self) -> Settings:
        self._load_secret_files()
        token = self.workflow_service_token.get_secret_value()
        if not is_loopback_host(self.workflow_host):
            if len(token) < 24 or token == "replace-with-a-random-local-token":
                raise ValueError(
                    "WORKFLOW_SERVICE_TOKEN must be a non-placeholder value containing at "
                    "least 24 characters when binding outside loopback"
                )

        resolved_paths = {
            "SOURCE_ROOT": self.source_root.resolve(),
            "WORK_ROOT": self.work_root.resolve(),
            "OUTPUT_ROOT": self.output_root.resolve(),
        }
        for name, path in resolved_paths.items():
            if path.parent == path:
                raise ValueError(f"{name} cannot be a filesystem root")
        if len(set(resolved_paths.values())) != len(resolved_paths):
            raise ValueError("SOURCE_ROOT, WORK_ROOT, and OUTPUT_ROOT must be distinct")
        path_items = list(resolved_paths.items())
        for index, (name, path) in enumerate(path_items):
            for other_name, other_path in path_items[index + 1 :]:
                if path.is_relative_to(other_path) or other_path.is_relative_to(path):
                    raise ValueError(f"{name} and {other_name} must not overlap")
        if self.selection_chunk_overlap_words >= self.selection_chunk_size_words:
            raise ValueError("SELECTION_CHUNK_OVERLAP_WORDS must be smaller than the chunk size")
        if self.clip_min_duration_ms >= self.clip_max_duration_ms:
            raise ValueError("CLIP_MIN_DURATION_MS must be smaller than CLIP_MAX_DURATION_MS")
        if self.candidate_warning_threshold > self.candidate_hard_ceiling:
            raise ValueError("CANDIDATE_WARNING_THRESHOLD cannot exceed the hard ceiling")
        if self.youtube_upload_chunk_size_bytes % (256 * 1024) != 0:
            raise ValueError("YOUTUBE_UPLOAD_CHUNK_SIZE_BYTES must be a multiple of 256 KiB")
        if self.framing_mode not in {"center_crop", "single_face_tracking", "fit_blur"}:
            raise ValueError("FRAMING_MODE must be fit_blur, center_crop or single_face_tracking")
        if self.framing_mode == "single_face_tracking":
            model_path = self.mediapipe_face_detector_model
            if model_path is None or not model_path.resolve().is_file():
                raise ValueError(
                    "MEDIAPIPE_FACE_DETECTOR_MODEL must name a model file for face tracking"
                )
        youtube_secret = self.youtube_client_secret.get_secret_value()
        encryption_key = self.youtube_credential_encryption_key.get_secret_value()
        youtube_values = (self.youtube_client_id, youtube_secret, encryption_key)
        if any((self.youtube_client_id, youtube_secret)) and not all(youtube_values):
            raise ValueError(
                "YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, and "
                "YOUTUBE_CREDENTIAL_ENCRYPTION_KEY must be configured together"
            )
        redirect = urlsplit(self.youtube_oauth_redirect_uri)
        if (
            redirect.scheme != "http"
            or redirect.hostname is None
            or not is_loopback_host(redirect.hostname)
            or redirect.username is not None
            or redirect.password is not None
            or redirect.query
            or redirect.fragment
        ):
            raise ValueError("YOUTUBE_OAUTH_REDIRECT_URI must be a loopback HTTP URL")
        return self

    def _load_secret_files(self) -> None:
        secret_fields = (
            ("database_url", "database_url_file", False, False),
            ("workflow_service_token", "workflow_service_token_file", True, False),
            ("openai_api_key", "openai_api_key_file", True, True),
            ("youtube_client_secret", "youtube_client_secret_file", True, True),
            (
                "youtube_credential_encryption_key",
                "youtube_credential_encryption_key_file",
                True,
                True,
            ),
        )
        for value_name, file_name, is_secret, allow_empty in secret_fields:
            configured_path = getattr(self, file_name)
            if configured_path is None:
                continue
            try:
                path = configured_path.resolve(strict=True)
                if not path.is_file():
                    raise ValueError("is not a regular file")
                value = path.read_text(encoding="utf-8").strip()
            except (OSError, ValueError) as error:
                raise ValueError(f"{file_name.upper()} cannot be read") from error
            if not value and not allow_empty:
                raise ValueError(f"{file_name.upper()} cannot be empty")
            if value_name == "database_url" and not value.startswith(
                ("postgresql://", "postgres://")
            ):
                raise ValueError("DATABASE_URL_FILE must contain a PostgreSQL connection URL")
            setattr(self, value_name, SecretStr(value) if is_secret else value)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
