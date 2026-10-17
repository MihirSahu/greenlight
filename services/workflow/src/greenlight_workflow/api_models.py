from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


def to_camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part.capitalize() for part in tail)


class APIModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        serialize_by_alias=True,
    )


class ExecutorStatus(APIModel):
    enabled: bool
    running: bool
    active_run_id: UUID | None
    lock_held: bool
    global_paused: bool


class SourceResetResponse(APIModel):
    source_id: UUID
    deleted_runs: int = Field(ge=0)
    deleted_clips: int = Field(ge=0)
    warning: str | None = None


class WorkflowControlResponse(APIModel):
    processing_paused: bool
    paused_at: datetime | None
    updated_at: datetime


class UpdateWorkflowControlRequest(APIModel):
    processing_paused: bool


class PublicationActionRequest(APIModel):
    action: Literal["skip", "retry"]


class HealthResponse(APIModel):
    service: str = "workflow"
    status: Literal["ok", "degraded", "unavailable"]
    version: str
    database: Literal["ok", "unavailable"] | None = None
    executor: ExecutorStatus | None = None
    detail: str | None = None


class TranscriptionConfigurationResponse(APIModel):
    provider: Literal["faster-whisper", "openai"] = "faster-whisper"
    model: str
    local_model: str | None = None
    language: str | None
    device: Literal["auto", "cpu", "cuda"]
    compute_type: str
    beam_size: int


class SelectionConfigurationResponse(APIModel):
    provider: Literal["openai"]
    model: str
    prompt_revision: str
    chunk_size_words: int
    chunk_overlap_words: int
    min_duration_ms: int
    max_duration_ms: int
    silence_gap_ms: int
    boundary_window_words: int
    overlap_threshold: float
    warning_threshold: int
    hard_ceiling: int


class RenderingConfigurationResponse(APIModel):
    framing_mode: Literal["center_crop", "single_face_tracking", "fit_blur"]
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
    scene_threshold: float
    face_sample_interval_ms: int
    caption_preset: Literal["clean-lower-third-v1"]


class ProcessingConfigurationResponse(APIModel):
    transcription: TranscriptionConfigurationResponse
    selection: SelectionConfigurationResponse
    rendering: RenderingConfigurationResponse


class CreateWorkflowRunRequest(APIModel):
    config_revision: int = Field(gt=0)


class WorkflowActionRequest(APIModel):
    action: Literal[
        "pause",
        "resume",
        "retry",
        "complete_review",
        "confirm_candidate_volume",
    ]
    candidate_hard_ceiling: int | None = Field(default=None, gt=0)


class WorkflowRunResponse(APIModel):
    id: UUID
    source_id: UUID
    thread_id: str
    graph_version: str
    config_revision: int
    status: str
    current_node: str | None
    attempt_count: int
    requested_at: datetime
    ready_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    required_action: Literal["confirm_candidate_volume", "retry"] | None = None


class WorkflowRunListResponse(APIModel):
    items: list[WorkflowRunResponse]
    total: int = Field(ge=0)


class WorkflowStateResponse(APIModel):
    workflow_run_id: UUID
    graph_version: str
    next: list[str]
    checkpoint: str | None
    values: dict[str, Any]


class SourceResponse(APIModel):
    id: UUID
    content_hash: str
    original_path: str
    file_size_bytes: str
    modified_at: datetime
    technical_metadata: dict[str, Any]
    status: str
    active_run_status: str | None
    ownership_acknowledged_at: datetime
    workflow_run_count: int
    created_at: datetime
    updated_at: datetime


class SourceListResponse(APIModel):
    items: list[SourceResponse]
    total: int = Field(ge=0)


class SourceScanRequest(APIModel):
    ownership_acknowledged: Literal[True]


class SourceScanResponse(APIModel):
    scanned: int
    registered: int
    existing: int
    skipped: int
    errors: list[str]
    removed: int = 0


class YouTubeConnectionResponse(APIModel):
    configured: bool
    connected: bool
    channel_id: str | None = None
    channel_title: str | None = None
    scopes: list[str] = Field(default_factory=list)
    analytics_ready: bool
    connected_at: datetime | None = None


class YouTubeOAuthStartResponse(APIModel):
    authorization_url: str


class YouTubeOAuthCallbackRequest(APIModel):
    code: str = Field(min_length=1)
    state: str = Field(min_length=1)


class AnalyticsSyncRequest(APIModel):
    pass


class AnalyticsSyncResponse(APIModel):
    published_clips: int = Field(ge=0)
    synchronized_clips: int = Field(ge=0)
    retrieved_at: datetime


class ArtifactCleanupRequest(APIModel):
    confirm_deletion: bool = False
    preview_token: str | None = Field(default=None, min_length=1)


class ArtifactCleanupResponse(APIModel):
    deletion_enabled: bool
    dry_run: bool
    retention_days: int = Field(gt=0)
    candidate_records: int = Field(ge=0)
    candidate_files: int = Field(ge=0)
    candidate_bytes: int = Field(ge=0)
    deleted_files: int = Field(ge=0)
    pruned_records: int = Field(ge=0)
    missing_files: int = Field(ge=0)
    errors: list[str]
    preview_token: str | None
