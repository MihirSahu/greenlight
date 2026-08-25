# Greenlight Implementation Plan

## Project status

This repository begins as a planning-only repository. No application code, framework scaffolding, containers, dependencies, credentials, or generated media are included yet.

## Objective

Build a local-first, Dockerized pipeline that turns owned long-form media into reviewed, scheduled YouTube Shorts:

```text
Source folder -> transcription -> clip selection -> vertical rendering -> captions -> review -> scheduling -> analytics
```

The system will be operated primarily through a CLI and background worker. A minimal web UI will provide settings, status, video previews, approval/rejection, scheduling visibility, and analytics. It will not provide timeline editing, caption editing, crop manipulation, or other media modifications.

## Finalized product decisions

- Process only media owned or licensed by the operator.
- Run locally as a Docker Compose application.
- Use a host-mounted source folder; never modify or delete source media.
- Start with one operator and one YouTube channel.
- Optimize the first release for talking-head, interview, podcast, speech, or similarly narrative media.
- Use automatic clip generation with mandatory human review before public scheduling.
- Upload approved videos privately first, then schedule publication through the official YouTube API.
- Keep every stage resumable, idempotent, and traceable from source file to published YouTube video.
- Use a CLI for processing, corrections, regeneration, and operations.
- Use a minimal web UI for settings and preview/review, not media editing.
- Start with a small number of fixed layout and caption presets.
- Prefer local transcription and media processing; allow optional local or hosted language models for clip ranking.
- Do not build multi-channel management, cross-platform publishing, or a full video editor in the first release.

## Technology decisions

### Web application

- Next.js with TypeScript
- shadcn/ui for the component system
- Drizzle ORM and Drizzle-managed SQL migrations
- Server-rendered pages where practical, with client-side JavaScript only for video playback and interactive controls
- No complex canvas, timeline, or crop editor

### Processing worker and CLI

- Python 3.12
- Typer for CLI commands
- FFmpeg and ffprobe for media inspection, cutting, encoding, audio normalization, vertical composition, and caption rendering
- faster-whisper for local transcription
- PySceneDetect for shot boundaries
- MediaPipe and/or YOLO for face and person detection
- ASS subtitles for styled, burned-in captions
- Ollama as the local language-model option
- Optional hosted language-model providers, sending transcript text only and never source video or audio

### Persistence and coordination

- PostgreSQL as the shared Dockerized datastore
- Drizzle migrations are the sole schema authority
- The Python worker uses compatible table mappings but does not create or mutate the schema independently
- PostgreSQL-backed jobs replace a separate queue service initially
- Workers claim jobs transactionally so retries and concurrent polling cannot process the same stage twice
- Persistent media artifacts live in mounted volumes rather than database blobs

PostgreSQL supersedes the earlier SQLite idea because the web and worker will be separate containers with concurrent access. It avoids shared-file locking and provides reliable transactional job claiming.

### External platform integration

- Official YouTube Data API for private uploads, metadata, processing status, and scheduled publishing
- Official YouTube Analytics API for channel-owner performance data where available
- OAuth 2.0 with one-time interactive authorization
- No browser automation for publishing
- No third-party social scheduling service

## Docker architecture

The complete application will be defined in Docker Compose.

### Required services

#### `web`

- Runs the Next.js application
- Provides settings, job status, review queues, preview playback, publication status, and analytics
- Reads and writes application state through Drizzle ORM
- Serves generated preview files from a controlled media endpoint rather than exposing arbitrary host paths

#### `worker`

- Runs the Python processing worker and CLI entry point
- Contains FFmpeg, ffprobe, faster-whisper, and computer-vision dependencies
- Scans the mounted source directory
- Performs transcription, selection, rendering, captioning, uploading, scheduling, and analytics synchronization
- Supports CPU operation, with an optional NVIDIA GPU configuration added later without changing the core workflow

#### `postgres`

- Stores settings, source records, candidates, jobs, approvals, schedules, upload records, and analytics snapshots
- Uses a named persistent volume
- Is not exposed outside the Compose network by default

### Optional service profile

#### `ollama`

- Enabled through an optional Compose profile
- Provides fully local clip-ranking inference
- Uses a persistent model volume
- May be replaced by a configured hosted model without changing the pipeline contract

### Storage mounts

- Source media: host bind mount, read-only inside the worker
- Work artifacts: persistent volume for transcripts, candidate manifests, previews, caption files, and intermediate renders
- Final exports: persistent volume or explicit host output directory
- Database: PostgreSQL named volume
- Credentials: runtime secrets or protected credential volume, never committed to Git

### Container behavior

- Containers will run as non-root users where practical.
- Services will include health checks.
- Startup will not automatically publish anything.
- Public scheduling remains impossible until OAuth is configured and a clip is approved.
- Compose configuration will support development and production-like local profiles.

## End-to-end pipeline

### 1. Source discovery

- Scan a configured source directory on demand and at a configurable interval.
- Support common FFmpeg-readable video formats.
- Use ffprobe to collect duration, dimensions, frame rate, codec, audio streams, and rotation metadata.
- Calculate a content hash and store file size plus modification time.
- Import identical content exactly once even if renamed.
- Never rename, move, overwrite, or delete source files.

### 2. Media preparation

- Normalize problematic variable-frame-rate media when required.
- Extract analysis audio as mono PCM or FLAC at the transcription model's expected sample rate.
- Preserve source audio/video synchronization offsets.
- Detect scene boundaries before generating crop paths.
- Store preparation artifacts so interrupted work can resume.

### 3. Transcription

- Transcribe locally with faster-whisper.
- Store word-level timestamps when alignment quality permits.
- Produce machine-readable JSON, plain text, and subtitle artifacts.
- Cache transcription by source content hash and model configuration.
- Record language, model, duration, and confidence-related metadata.

### 4. Clip selection

Use a hybrid process rather than relying on a language model alone:

1. Divide the timestamped transcript into candidate windows.
2. Detect sentence boundaries, questions, hooks, topic transitions, punchlines, quotable statements, and complete ideas.
3. Reject segments that require too much missing context.
4. Score opening strength, self-containment, payoff, density, and duration.
5. Optionally ask a local or hosted language model to rank candidates and return word indices rather than calculated timestamps.
6. Resolve selected word indices back to measured timestamps.
7. Snap starts and ends to sentence boundaries and nearby silence where safe.
8. Deduplicate heavily overlapping candidates.
9. Preserve the score, rationale, selection configuration, and transcript excerpt.

The first release will favor coherent clips over claims of predicting virality.

### 5. Automatic reframing

- Produce 1080x1920, 9:16 output by default.
- Support fixed presets: center crop, face tracking, speaker tracking, stacked layout, split-screen layout, and manual sidecar configuration.
- Detect shots first and reset crop tracking across cuts.
- Track face/person position with temporal smoothing, dead zones, and maximum pan speed to avoid jitter.
- Use active-speaker signals where practical for multi-person footage.
- Fall back deterministically to center crop when tracking confidence is insufficient.
- Generate a low-resolution preview before the final encode.
- Store crop paths and settings as reproducible sidecar data.
- Reframing corrections are made through CLI flags or sidecar files, not the web UI.

### 6. Captions and final rendering

- Burn captions with FFmpeg and ASS subtitle styling.
- Begin with a small set of fixed presets such as clean lower-third, bold highlighted word, karaoke fill, and boxed high-contrast.
- Respect safe areas occupied by the YouTube interface.
- Normalize audio to a consistent target suitable for online video.
- Render H.264 video with AAC audio and fast-start metadata.
- Preserve the caption source, render configuration, FFmpeg command metadata, and output checksum.
- Caption corrections occur through sidecar files and CLI regeneration, not through the web UI.

### 7. Review

Every candidate enters a review state after its preview is rendered.

The reviewer can:

- Play the preview.
- Inspect its source, timestamps, duration, transcript excerpt, selection rationale, suggested metadata, and current presets.
- Approve or reject it.
- See processing errors and retry status.

Approval and rejection change workflow state only. The UI will not alter frames, timestamps, captions, crop paths, titles, or descriptions. Any content or metadata override is supplied by CLI or versioned sidecar configuration and then regenerated.

### 8. Scheduling and uploading

- Approved clips receive the next available slot from a configurable cadence and timezone.
- Enforce daily upload limits and minimum spacing between posts.
- Upload through the official resumable YouTube upload API.
- Upload as private first.
- Set title, description, tags, category, audience declaration, synthetic-media declaration when applicable, and scheduled publication time.
- Poll YouTube processing status before considering the upload complete.
- Store the YouTube video ID and upload response without exposing OAuth credentials.
- Use idempotency keys and database uniqueness constraints to prevent duplicate uploads during retries.
- Never force a public upload when scheduling or processing validation fails.

### 9. Analytics

- Synchronize available owner-authorized metrics on a configurable interval.
- Store timestamped snapshots for views, likes, comments, watch-related metrics, and other Shorts metrics exposed by the APIs.
- Display per-clip results and basic aggregate trends.
- Preserve selection and render features alongside results for later analysis.
- Do not automatically change ranking behavior from analytics in the first release.
- Add feedback-driven ranking only after enough trustworthy data exists.

## Minimal web UI scope

### Dashboard

- Service and worker health
- Counts by pipeline state
- Recent failures
- Next scheduled publications
- Storage and credential-status warnings

### Sources

- Imported source list
- Technical metadata
- Transcription and processing state
- Candidate counts

### Review queue

- Preview player
- Transcript excerpt and source timestamp
- Selection score and rationale
- Suggested publishing metadata shown read-only
- Approve and reject actions

### Schedule

- Read-only publication queue and YouTube processing status
- Global cadence configured under settings
- Per-video rescheduling performed through CLI in the first release

### Analytics

- Published clips
- Current metrics and simple historical trends
- Last successful synchronization

### Settings

- Source and output mount-relative paths
- Scan interval
- Whisper model, language, and processing device
- Clip duration range and maximum candidates
- Overlap and selection thresholds
- Language-model provider and model name
- Default framing and caption presets
- Publishing timezone, cadence, daily limit, and privacy behavior
- YouTube channel and OAuth connection status
- Analytics synchronization interval

Secrets will not be displayed after entry. Prefer CLI or Docker secrets for provider keys. The settings UI may show only whether required credentials are configured.

## CLI scope

Planned commands:

```text
greenlight doctor
greenlight scan
greenlight process [source-id]
greenlight run
greenlight serve-worker
greenlight list sources|clips|jobs|schedule
greenlight approve <clip-id>
greenlight reject <clip-id>
greenlight regenerate <clip-id> [overrides]
greenlight schedule <clip-id> <datetime>
greenlight publish
greenlight analytics sync
greenlight retry <job-id>
greenlight pause
greenlight resume
```

The CLI remains the authoritative interface for operational and corrective actions.

## Core data model

### `sources`

- Identity and content hash
- Original path and technical metadata
- Import and processing state
- Source ownership/authorization acknowledgement

### `transcripts`

- Source and model configuration
- Artifact paths
- Language and timing metadata
- Version and checksum

### `clip_candidates`

- Source relationship
- Start/end word indices and timestamps
- Transcript excerpt
- Scores and rationale
- Review state
- Selected render preset versions

### `artifacts`

- Artifact type and path
- Checksum
- Producing stage and configuration hash
- Creation and retention metadata

### `jobs` and `job_events`

- Stage, status, attempts, lease, and idempotency key
- Structured progress and errors
- Start, completion, and retry timestamps

### `schedules`

- Clip relationship
- Timezone and publication time
- Status and cadence allocation

### `youtube_uploads`

- Clip relationship
- YouTube video ID
- Upload, processing, privacy, and publication state
- Request idempotency metadata

### `analytics_snapshots`

- YouTube video relationship
- Retrieval timestamp
- Available metric values

### `settings`

- Validated non-secret application configuration
- Revision history for settings that affect generated artifacts

## Artifact layout

Artifacts will be organized by immutable IDs rather than display names:

```text
work/
  sources/<source-id>/
    source.json
    audio/
    transcript/
    scenes/
  clips/<clip-id>/
    candidate.json
    framing.json
    captions.ass
    preview.mp4
    final.mp4
    metadata.json
```

Changing an input configuration creates a new artifact version instead of silently overwriting the prior result.

## Reliability and security requirements

- Source mounts remain read-only.
- No automatic source deletion or cleanup.
- No credentials, OAuth tokens, local databases, or generated media committed to Git.
- Provide a restrictive `.gitignore` before credentials or media are introduced.
- Encrypt OAuth refresh tokens at rest or keep them in a protected runtime credential store.
- Validate all paths and prevent traversal outside configured mounts.
- Restrict preview endpoints to known artifact IDs.
- Bind the local UI to loopback by default.
- Require authentication before allowing non-loopback deployment.
- Add a global pause control that prevents new processing and uploads.
- Separate processing approval from publication state.
- Record structured audit events for approvals, schedules, uploads, retries, and failures.
- Back off on rate limits and network errors.
- Never retry an ambiguous upload until YouTube state has been reconciled.
- Declare made-for-kids and synthetic-media status explicitly through validated configuration.

## Observability

- Structured JSON logs with source, clip, job, and upload IDs
- Stage progress recorded in job events
- Container health checks
- Dashboard visibility for stalled or failed jobs
- Error classes that distinguish retryable, user-action-required, and permanent failures
- Retention policy for intermediate artifacts and logs, with destructive cleanup disabled by default

## Reference projects

Use focused MIT-licensed repositories as implementation references rather than combining their codebases wholesale:

- [AutoClip](https://github.com/artbyjazi/autoclip): resumable stage artifacts, local transcription and LLM options, selection, speaker tracking, caption rendering, and preview workflow.
- [ClipsAI](https://github.com/ClipsAI/clipsai): transcript-based segmentation and speaker-aware vertical reframing.
- [MarkSoft AutoShorts](https://github.com/NYOGamesCOM/AutoAI): local selection, subject tracking, and direct YouTube OAuth publishing patterns.
- [ClippyMe](https://github.com/fralapo/clippyme): sentence and silence boundary alignment, scene-aware reframing, caption presets, and resilient processing patterns.

Any MIT-licensed code copied or adapted must retain its required copyright and license notices. Avoid copying AGPL-licensed code from projects such as ViralMint or podcli unless the project deliberately adopts compatible AGPL obligations. High-level product ideas may be studied without importing their implementation.

## Testing strategy

### Unit tests

- File hashing and duplicate detection
- State transitions and job claiming
- Transcript segmentation and candidate scoring
- Timestamp and word-index resolution
- Schedule slot allocation
- Idempotency and duplicate-upload prevention
- Settings validation

### Integration tests

- FFmpeg/ffprobe processing against representative fixtures
- Transcription artifact generation
- Crop-path and caption rendering
- PostgreSQL migrations and worker transactions
- Web review state changes
- Mocked YouTube upload, processing, scheduling, and analytics flows

### Golden-media tests

Maintain a small, owned test set covering:

- Single centered speaker
- Multiple speakers
- Camera cuts
- Screen or gameplay plus speaker
- Variable frame rate
- Noisy audio
- Long silence and rapid speech

Validate output dimensions, codecs, audio presence and loudness, caption timing, crop continuity, speaker visibility, and coherent clip boundaries. Visual quality requires human acceptance in addition to automated assertions.

### End-to-end validation

- Run the Compose stack in an isolated test profile.
- Process one owned source from discovery through review.
- Upload only to a test channel as private.
- Verify retry behavior cannot create duplicate videos.
- Verify scheduling and analytics synchronization before enabling production credentials.

## Implementation phases

### Phase 1: Repository and container foundations

- Establish monorepo layout for web, worker, shared contracts, and infrastructure.
- Add Dockerfiles and Compose services without publication credentials.
- Add PostgreSQL and Drizzle migrations.
- Add configuration validation, health checks, logging, and `.gitignore` protections.

### Phase 2: Ingestion and transcription

- Implement source scanning, hashing, ffprobe inspection, job state, preparation, faster-whisper transcription, and artifact caching.

### Phase 3: Selection, reframing, and captions

- Implement hybrid selection, boundary alignment, scene detection, initial framing presets, preview rendering, caption presets, and final rendering.

### Phase 4: Minimal web review

- Implement Next.js settings, source status, preview player, transcript/rationale display, approval/rejection, schedule visibility, and failure display using shadcn/ui.

### Phase 5: YouTube scheduling

- Implement OAuth provisioning, private resumable uploads, metadata, processing reconciliation, cadence allocation, scheduled publication, and duplicate prevention.

### Phase 6: Analytics

- Implement metric synchronization, snapshots, per-clip displays, and simple aggregates.

### Phase 7: Hardening

- Add the golden-media suite, GPU profile, interruption recovery, rate-limit behavior, credential protection, artifact retention controls, and operational documentation.

## First-release acceptance criteria

The first release is complete when it can:

- Discover owned media without altering or duplicating it.
- Resume all processing stages after interruption.
- Produce timestamped transcripts and coherent candidate clips.
- Render stable 9:16 previews with readable, synchronized captions.
- Present every candidate in the minimal web review queue.
- Prevent public scheduling until the candidate is approved.
- Upload each approved clip no more than once.
- Schedule publication using the configured cadence and timezone.
- Reconcile YouTube processing and publication status.
- Synchronize and display basic analytics.
- Run as a documented Docker Compose application.

## Explicitly deferred

- Browser-based timeline editing
- Interactive crop or caption editing
- Multiple operators and role-based permissions
- Multiple YouTube channels
- TikTok, Instagram, or other platform publishing
- Automatic public posting without review
- Automatic analytics-driven prompt or model changes
- Generative faceless-video creation
- Trend scraping or competitor analysis
- Cloud-hosted multi-tenant operation
- Automatic deletion of source or generated media

## Commercial and policy considerations

- The workflow must preserve proof that source media is owned or licensed.
- Background music and embedded third-party assets require their own rights.
- Original ownership does not guarantee YouTube monetization if output becomes repetitive or mass-produced.
- Human review, substantive source material, and transparent channel authorship remain important.
- API quota, audit, and privacy restrictions must be verified again when YouTube integration is implemented.

