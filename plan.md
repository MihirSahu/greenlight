# Greenlight Implementation Plan

## Project status

Phases 1 through 7 are implemented. Owned-media ingestion, faster-whisper transcription, chunked LLM selection, deterministic candidate guards, reframing, captions, sequential previews, immutable settings revisions, the human review UI, encrypted YouTube OAuth, private resumable upload, processing reconciliation, immediate publication, explicit analytics synchronization, resilience controls, golden-media evaluation tooling, and final Docker Compose packaging are available. Generated media and operator-owned golden fixtures are intentionally not included.

## Objective

Build a local-first pipeline that turns owned long-form media into reviewed, published YouTube Shorts, with Docker Compose used to package the final deployment:

```text
Source folder -> transcription -> LLM candidate selection -> vertical rendering -> captions -> review -> publication -> analytics
```

The system will be operated entirely through a web UI backed by an internal Python workflow service. The web UI will provide configuration, workflow control and monitoring, video previews, editable publication metadata, approval/rejection, publication status, and analytics. It will not provide regeneration, timeline editing, direct caption editing, crop manipulation, or other interactive media editing in the MVP.

## Finalized product decisions

- Process only media owned or licensed by the operator.
- Run the web app, Python workflow service, and PostgreSQL directly on the host during development and testing.
- Use Docker Compose only for the final packaged deployment and its release smoke test.
- Use a host-mounted source folder; never modify or delete source media.
- Start with one operator and one YouTube channel.
- Optimize the first release for talking-head, interview, podcast, speech, or similarly narrative media.
- Use automatic clip generation with mandatory human review before publication.
- Treat approval as authorization to render and publish the clip; upload it privately first, reconcile YouTube processing, and make it public as soon as it is ready.
- Keep every stage resumable, idempotent, and traceable from source file to published YouTube video.
- Use the web UI as the sole operator interface for processing, metadata editing, review, publication, and monitoring.
- Keep the web UI operationally complete but avoid interactive timeline, caption, or crop editing.
- Limit MVP preview generation to center crop and single-face tracking, plus one clean lower-third caption preset.
- Use LangGraph as a durable workflow runtime with explicit, predetermined paths rather than autonomous agent loops.
- Use `gpt-5.6-luna` to identify all interesting, self-contained transcript spans, with deterministic validation and deduplication after model output.
- Favor high candidate recall and create as many viable clips per source as possible, subject only to an explicit volume guard: warn at 50 candidates and stop for operator confirmation at a configurable hard ceiling of 200 rather than silently truncating results.
- Execute only one media-processing operation at a time across the application in the first release.
- Trigger scans, source processing, retries, resumptions, uploads, and manual analytics synchronization explicitly through the web UI; service startup does not create new work automatically.
- Do not build multi-channel management, cross-platform publishing, or a full video editor in the first release.

## Technology decisions

### Web application

- Next.js with TypeScript
- shadcn/ui for the component system
- Drizzle ORM and Drizzle-managed SQL migrations
- Server-rendered pages where practical, with client-side JavaScript only for video playback and interactive controls
- No complex canvas, timeline, or crop editor

### Workflow service

- Python 3.12
- LangGraph `StateGraph` for explicit, checkpointed source-video workflows
- FastAPI for an internal workflow-control and inspection API used by the Next.js server
- FFmpeg and ffprobe for media inspection, cutting, encoding, audio normalization, vertical composition, and caption rendering
- faster-whisper with Whisper `large-v3` as the accuracy-oriented local transcription default and `turbo` as a faster configurable option
- OpenAI Responses API with `gpt-5.6-luna`, low reasoning effort, and Structured Outputs for high-recall transcript-span selection
- PySceneDetect for shot boundaries
- MediaPipe for MVP single-face detection and tracking
- ASS subtitles for styled, burned-in captions

### Persistence and coordination

- PostgreSQL as the shared datastore
- Drizzle migrations are the sole schema authority for Greenlight domain tables; Python uses mappings generated or checked against that schema and does not run independent domain migrations
- Next.js/Drizzle directly writes operator-owned state: validated settings, review decisions, and editable publication metadata
- The Python workflow service writes processing-owned state: workflow runs and events, transcripts, candidates, artifacts, uploads, publication state, and analytics; workflow-control commands go through FastAPI so graph transitions and checkpoints remain coordinated
- Neither service independently mutates the other service's owned transition columns; shared records use database constraints and revision checks to reject stale updates
- LangGraph manages only checkpoint tables in a dedicated PostgreSQL `langgraph` schema as a narrow exception to Drizzle schema ownership
- A fixed-key, session-level PostgreSQL advisory lock acquired with `pg_try_advisory_lock` on a dedicated connection prevents more than one processing operation from executing at a time
- Every successful acquisition receives a monotonically increasing PostgreSQL transaction ID as its execution-fence token; running-state writes require the run's current token, so a stale owner cannot commit after a handoff
- Reconciliation, run claiming, and fenced terminal-state transitions execute on the same PostgreSQL session that owns the advisory lock, eliminating separate-connection gaps around proving ownership
- Hold that lock across one continuous graph execution and release it only when the graph pauses for review or external processing, is explicitly paused, fails, or completes; after lock loss, the old owner cancels active work but performs no fresh run-state write, leaving the `running` row for the next lock owner to reconcile
- Workflow executions leave a durable `running` row and non-workflow media operations such as scans leave a durable `workflow_operation_claims` marker. If a new owner finds either, hold the new lock through a bounded handoff barrier longer than the prior owner's lock-loss probe window, then reconcile every abandoned marker before starting work with a new fence token.
- CPU-bound libraries and media commands must run off the asyncio event loop in cancellation-aware child processes; cancellation must terminate the complete child process group inside the lock handoff's cancellation allowance. On Windows, the workflow service owns a kill-on-close Job Object inherited by every media descendant, so fail-closed process exit still terminates descendants after a group leader has disappeared. If guarded work does not acknowledge cancellation by the deadline, the workflow service exits immediately instead of unwinding into an unsafe handoff.
- The source folder supplies newly discovered work; `workflow_runs` records supply durable runnable, waiting, failed, and completed state
- The workflow service selects the oldest explicitly accepted runnable workflow directly from PostgreSQL; there is no jobs table, message broker, or generic worker queue
- Persistent media artifacts live in mounted volumes rather than database blobs

PostgreSQL supersedes the earlier SQLite idea because the web and workflow services are separate processes accessing shared application state in both native development and final deployment. It provides durable LangGraph checkpointing, atomic workflow-state transitions, and a global single-executor advisory lock without shared-file locking. A non-expiring operation marker covers lock-loss handoff for scans; it is reconciled only by a replacement advisory-lock owner and is not a lease or heartbeat protocol.

### External platform integration

- OpenAI Responses API for transcript-text analysis only; source audio and video are never sent to the selection model
- Official YouTube Data API for private uploads, metadata, processing status, and immediate publication after approval
- Official YouTube Analytics API for channel-owner performance data where available
- OAuth 2.0 with one-time interactive authorization
- No browser automation for publishing
- No third-party social scheduling service

## Development and deployment architecture

### Native development and testing

- The developer starts PostgreSQL manually on the host and applies Drizzle migrations to a dedicated development or test database.
- The developer starts the Next.js development server and Python FastAPI workflow service as ordinary host processes, using package scripts or IDE run configurations rather than a Greenlight operator CLI.
- FFmpeg, ffprobe, Python model dependencies, and optional CUDA libraries are installed in the host development environment.
- The browser UI is the only way to request source scans, start workflows, retry failures, resume review interrupts, publish clips, or synchronize analytics.
- Starting the web or workflow service does not create or initiate new work. After a crash, the workflow service may reconcile a previously accepted web action, but it must not start an unrequested source.
- Automated tests run directly on the host against isolated temporary artifacts and a dedicated PostgreSQL test database. Docker is not required for the normal test loop.

### Final Docker Compose deployment

The complete application will be packaged in Docker Compose only after the native application works end to end.

### Required services

#### `web`

- Runs the Next.js application
- Provides settings, workflow controls and status, review queues, preview playback, publication status, and analytics
- Reads shared application state and writes only operator-owned settings, review decisions, and publication metadata through Drizzle ORM
- Calls the workflow service over a configured loopback URL in development and its internal Compose-network URL in final deployment for scans, graph execution, state inspection, interruption, resumption, retry, publication, and pause controls
- Serves generated preview files from a controlled media endpoint rather than exposing arbitrary host paths

#### `workflow`

- Runs the internal FastAPI service, LangGraph runtime, and single workflow executor
- Contains FFmpeg, ffprobe, faster-whisper, and computer-vision dependencies
- Scans the mounted source directory
- Runs one LangGraph workflow operation at a time for transcription, LLM-assisted candidate selection, rendering, captioning, uploading, publication, and analytics synchronization
- Reconciles interrupted workflows and previously accepted runnable actions from PostgreSQL when the service starts without promoting unrequested sources
- Supports CPU operation, with an optional NVIDIA GPU configuration added later without changing the core workflow

#### `postgres`

- Stores settings, source records, candidates, workflow runs and events, approvals, upload/publication records, and analytics snapshots
- Uses a named persistent volume
- Is not exposed outside the Compose network by default

### Storage mounts

- Source media: host bind mount, read-only inside the workflow service
- Work artifacts: persistent volume for transcripts, candidate manifests, previews, caption files, and intermediate renders
- Final exports: persistent volume or explicit host output directory
- Database: PostgreSQL named volume
- Credentials: runtime secrets or protected credential volume, never committed to Git

### Container behavior

- Containers will run as non-root users where practical.
- Services will include health checks.
- Startup will not automatically publish anything.
- Public publication remains impossible until OAuth is configured, required metadata is valid, and a clip is approved.
- The workflow executor runs with concurrency `1`; the PostgreSQL advisory lock enforces the same rule even if another workflow-service instance is started accidentally.
- Compose configuration targets final local deployment rather than the day-to-day development or test loop.

## Workflow orchestration

Each LangGraph thread processes exactly one source video through six coarse-grained workflow nodes. Lower-level operations remain ordinary Python functions called inside those nodes.

### LangGraph nodes

#### 1. `prober` — Prober

- Validate the registered source path, ownership acknowledgement, content identity, and required configuration.
- Run ffprobe and persist duration, streams, codecs, dimensions, frame rate, and rotation metadata.
- Complete once per source and route to `transcriber`.

#### 2. `transcriber` — Transcriber

- Prepare normalized analysis audio while preserving synchronization offsets.
- Run faster-whisper and persist the transcript, word timestamps, model configuration, and checksums.
- Split the word-indexed transcript into ordered overlapping chunks for high-recall analysis.
- Complete once per source and route to `analyzer`.

#### 3. `analyzer` — Analyzer

- Process one transcript chunk per invocation with `gpt-5.6-luna` and persist the raw Structured Output.
- Advance the transcript-chunk cursor and self-loop while chunks remain.
- After the final chunk, resolve word indices, enforce duration and speech rules, snap boundaries, globally deduplicate near-identical spans, and persist all validated candidates in source order.
- Route to `previewer` only after selection and global deduplication are complete.

#### 4. `previewer` — Previewer

- Load one candidate that does not yet have a valid preview.
- Detect scenes and a single face, choose center crop or single-face tracking, build the crop path and clean lower-third captions, render the preview, checksum and register its artifacts, and advance the preview cursor.
- Process one candidate per invocation and self-loop while candidates remain.
- Route to `finalizer` after every candidate has a preview.

#### 5. `finalizer` — Finalizer

- On its first invocation, issue the human-review interrupt before performing any final-render side effects and release the executor advisory lock.
- Save review decisions and metadata edits incrementally while remaining interrupted until every candidate is approved or rejected, or the reviewer explicitly chooses **Reject remaining**.
- Treat approval as publication authorization; the MVP has no regeneration state or revision loop.
- Load and render one approved clip per invocation, register the final artifact, advance the approved-clip cursor, and self-loop while approved clips remain.
- Route to `publisher` when final rendering is complete, including when the reviewer approved no clips.

#### 6. `publisher` — Publisher

- Load the oldest finalized, publication-authorized clip requiring publication work.
- Perform or resume the idempotent private upload, reconcile YouTube processing, make the video public immediately when ready, record the result, and advance the publication cursor.
- Process one finalized clip or one upload-reconciliation attempt per invocation and self-loop while publication work remains.
- Release the executor advisory lock during external processing waits rather than sleeping or holding a database transaction.
- Mark the source workflow complete and route to `END` when no publication work remains.

### Graph edges and loops

```text
START
  -> Prober
  -> Transcriber
  -> Analyzer
       -> Analyzer      while transcript chunks remain
       -> Previewer     after global validation and deduplication
  -> Previewer
       -> Previewer     while preview candidates remain
       -> Finalizer     when every preview is ready
  -> Finalizer
       -> Finalizer     while approved clips remain
       -> Publisher     when final rendering is complete
  -> Publisher
       -> Publisher     while publication or reconciliation work remains
       -> END           when the source workflow is complete
```

- The graph is a predetermined workflow, not an autonomous agent. No model chooses tools, adds nodes, or changes routing dynamically; the model is used only inside `analyzer`.
- Nodes are intentionally coarse-grained, but a looping node processes only one repeatable unit per invocation so LangGraph creates a checkpoint after every transcript chunk, preview candidate, approved clip, and publication attempt.
- `analyzer` and `previewer` do not alternate. All transcript chunks are analyzed and globally deduplicated before expensive preview rendering begins.
- Graph state carries explicit transcript-chunk, preview-candidate, approved-clip, and publication cursors so self-loops resume deterministically.
- Graph state contains only immutable IDs, configuration revisions, artifact references, statuses, and small JSON-serializable values. Video, audio, full transcripts, frames, and detection data remain in artifact storage.
- The mutable execution-fence token is supplied through each invocation's LangGraph runtime configuration, never checkpointed as graph state, so review resumptions and crash recovery always use the newly claimed fence.
- Each `workflow_runs` record stores an immutable `graph_version`. Incompatible graph changes receive a new version, and old graph definitions remain runnable until their active runs finish or are explicitly migrated.
- Graph `3.0.0` remains the frozen pre-publication contract for historical checkpoints; new Phase 5 runs use graph `4.0.0`, whose publisher performs the durable YouTube flow.
- Each expensive or side-effecting node is idempotent and keyed by its inputs and configuration revision.
- A failed or interrupted workflow resumes from its latest valid checkpoint without silently overwriting prior artifacts.
- Candidate previews, final renders, uploads, and other operations run sequentially. The MVP does not use parallel graph branches or fan-out execution.
- A web-triggered scan registers unseen source content hashes but does not create workflow work. An explicit **Start** action creates a new `workflow_runs` record and LangGraph thread for that source.
- A source can have many workflow runs. Full reprocessing creates a new run with immutable graph and configuration versions; retries and review resumptions continue the existing run.
- A workflow paused for human review releases the global executor advisory lock. Another explicitly started source may run while the first is waiting, but the service still executes only one runnable operation at a time.
- Web actions make a selected source, retry, or resumed workflow runnable. The service does not automatically promote newly discovered sources to runnable state.
- If more than one previously accepted action is runnable after a restart, workflows are selected directly from `workflow_runs` in stable FIFO order using their ready and request timestamps.
- The source folder is the discovery backlog for new inputs, while `workflow_runs` represents explicitly accepted starts, retries, resumptions, approvals, and publication work that cannot be expressed by files alone.
- Web control actions commit their requested domain-state transition before returning success, so a workflow-service restart cannot lose an accepted start, retry, review completion, resume, or publication request. Review completion stores a pending resume payload on the run; Python sends it as `Command(resume=...)` only while the LangGraph checkpoint has an active interrupt, then clears it after the graph reaches a new durable wait or completion state.
- An active workflow polls for pause through one dedicated autocommit PostgreSQL connection that is reused until the operation stops; it does not reconnect for each poll.
- No generic jobs table, in-memory task queue, message broker, or separate queue service is used.
- Finalized, publication-authorized clips in PostgreSQL form a FIFO publication backlog; terminal failed or operator-action attempts remain visible but do not block later clips. The operator can retry or explicitly skip a terminal attempt, and no separate publication queue is required.
- Greenlight domain tables remain the product source of truth. LangGraph checkpoints record orchestration position and may be rebuilt or discarded without replacing source, clip, approval, upload, or publication records.
- This section is the authoritative node contract and must be updated whenever the graph changes.

## End-to-end pipeline

### 1. Source discovery

- Scan a configured source directory only when requested through the web UI in the MVP.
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
- Default to Whisper `large-v3` when transcript quality is preferred; allow `turbo` for faster iteration and lower compute use.
- Prefer CUDA with FP16 when a compatible NVIDIA GPU is available; support CPU INT8 as the portable fallback.
- Store word-level timestamps when alignment quality permits.
- Produce machine-readable JSON, plain text, and subtitle artifacts.
- Cache transcription by source content hash and model configuration.
- Record language, model, duration, and confidence-related metadata.

### 4. LLM-assisted candidate selection

The first release uses a hosted language model to maximize discovery of interesting, self-contained clips across the entire transcript:

1. Split the word-indexed transcript into ordered, overlapping chunks sized for reliable high-recall analysis rather than relying on one very long prompt.
2. Send transcript text only to `gpt-5.6-luna` through the OpenAI Responses API with low reasoning effort and a versioned prompt.
3. Ask for every viable span in each chunk, not only a top-ranked subset. Suitable spans include strong hooks, surprising or useful claims, concise explanations, stories, emotional moments, debates, questions with satisfying answers, and complete punchlines or payoffs.
4. Require Structured Outputs containing start and end word indices, a concise selection reason, hook text, and topical tags. The model does not calculate timestamps or publishing metadata.
5. Process transcript chunks sequentially with overlap so candidates crossing chunk boundaries are not lost.
6. Resolve returned word indices to measured timestamps, snap boundaries to nearby sentence ends and silence, and reject invalid, overly short, overly long, silent, or context-dependent spans.
7. Deduplicate only near-identical or substantially overlapping candidates. Preserve distinct clips that overlap but tell different self-contained stories.
8. Keep every validated candidate in source chronology. At 50 candidates, pause before preview rendering and require explicit confirmation to preview them all. At the configurable hard ceiling of 200, enter `user-action-required` and require the operator to raise the per-run ceiling before continuing; never silently truncate candidates.
9. Preserve the provider, model snapshot or alias, prompt revision, chunk boundaries, raw structured response artifact, selection reason, and deterministic validation decisions.

`gpt-5.6-luna` is the initial default because it is designed for cost-sensitive, high-volume workloads while supporting long context and Structured Outputs. Candidate-selection quality must be measured on the owned golden-media set; `gpt-5.6-terra` remains a configurable quality comparison if Luna misses too many useful moments.

### 5. Automatic reframing

- Produce 1080x1920, 9:16 output by default.
- Support two deterministic MVP modes: center crop and single-face tracking.
- Detect shots first and reset crop tracking across cuts.
- Use MediaPipe to track one face with temporal smoothing, dead zones, and maximum pan speed to avoid jitter.
- Fall back deterministically to center crop when tracking confidence is insufficient.
- Generate a low-resolution preview before the final encode.
- Store crop paths and settings as reproducible sidecar data.

### 6. Captions and final rendering

- Burn captions with FFmpeg and ASS subtitle styling.
- Use one fixed, clean lower-third caption preset in the MVP.
- Respect safe areas occupied by the YouTube interface.
- Normalize audio to a consistent target suitable for online video.
- Render H.264 video with AAC audio and fast-start metadata.
- Preserve the caption source, render configuration, FFmpeg command metadata, and output checksum. Bind approval to the preview's exact scene, framing, and caption artifact IDs and checksums, and reuse those artifacts for the final render.

### 7. Review

Every candidate enters a review state after its preview is rendered.

The reviewer can:

- Play the preview.
- Inspect its source, timestamps, duration, transcript excerpt, generation boundaries, and current presets.
- Edit and validate its title, description, tags, category, audience declaration, and synthetic-media declaration.
- Approve and authorize publication, reject it, or explicitly reject all remaining candidates.
- See processing errors, workflow history, and retry status.

Decisions and metadata edits are saved incrementally, but the workflow remains at the review interrupt until every candidate has a decision or the reviewer chooses **Reject remaining**. Approval authorizes final rendering and publication. The MVP has no regeneration controls and does not directly manipulate frames, timelines, caption timing, or crop paths.

### 8. Uploading and publication

- Approval immediately records a durable publication-authorized item; after the clean review gate closes and its final render succeeds, the clip becomes eligible in the FIFO publication backlog.
- Upload through the official resumable YouTube upload API.
- Upload as private first.
- Set the reviewer-approved title, description, tags, category, audience declaration, and synthetic-media declaration when applicable.
- Poll YouTube processing status, then make the video public immediately when processing and validation succeed; record publication only when YouTube's response confirms public privacy.
- Store the YouTube video ID and upload response without exposing OAuth credentials.
- Use idempotency keys and database uniqueness constraints to prevent duplicate uploads during retries.
- Reconcile ambiguous uploads before retrying and never make a video public when metadata or processing validation fails.
- Do not implement scheduling, cadence allocation, timezones, daily limits, or delayed publication in the MVP.

### 9. Analytics

- Synchronize available owner-authorized metrics when explicitly triggered through the web UI in the MVP.
- Store timestamped snapshots for views, likes, comments, watch-related metrics, and other Shorts metrics exposed by the APIs.
- Display per-clip results and basic aggregate trends.
- Preserve LLM-selection, validation, and render features alongside results for later analysis.
- Do not automatically change the selection prompt, model, or validation rules from analytics in the first release.

## Minimal web UI scope

### Dashboard

- Web and workflow-service health
- Counts by pipeline state
- Recent failures
- Global pause, resume, and source-scan controls, with paused state persisted in PostgreSQL
- Pending publication count and recent publications
- Storage and credential-status warnings

### Sources

- Imported source list
- Technical metadata
- Transcription and processing state
- Candidate counts
- Start a new run, retry an existing run, and inspect workflow history

### Review queue

- Preview player
- Transcript excerpt and source timestamp
- Candidate boundaries and chronological position
- LLM selection reason, hook, and topical tags
- Editable and validated title, description, tags, category, audience declaration, and synthetic-media declaration
- **Approve & publish**, reject, and **Reject remaining** actions
- Candidate-volume warning and hard-ceiling confirmation when applicable

### Publications

- Read-only FIFO publication backlog
- Upload, YouTube processing, reconciliation, and public-state status
- Retry, reconcile, or explicitly skip actions for failed or ambiguous publication attempts

### Analytics

- Published clips
- Current metrics and simple historical trends
- Last successful synchronization

### Settings

- Source and output mount-relative paths
- Whisper model, language, processing device, and compute type
- Transcript-analysis provider, `gpt-5.6-luna` model setting, prompt revision, chunk size, and chunk overlap
- Clip duration range, candidate warning threshold (default 50), and hard ceiling (default 200)
- Silence, boundary, and overlap thresholds
- Default framing mode: center crop or single-face tracking, with runtime capability validation before a settings revision is saved or a run is created
- Default YouTube category, audience declaration, and synthetic-media declaration
- YouTube channel and OAuth connection status
- Last analytics synchronization status

Secrets will not be displayed after entry. Use protected local environment variables during development and Docker secrets or protected runtime credential storage for final deployment. The settings UI may show only whether OpenAI and YouTube credentials are configured.

## Web control surface and internal API

The web UI is the sole operator-facing control surface. There is no Greenlight CLI package or command entry point in the MVP.

The Next.js server calls a small internal API over a configured loopback URL during development and an internal Docker Compose network URL in final deployment. It supports:

- Health and readiness inspection
- On-demand source scanning
- Starting, pausing, and resuming global processing
- Starting, inspecting, interrupting, resuming, and retrying source-video workflows
- Reading safe summaries of current and historical LangGraph state
- Editing validated publication metadata
- Approving candidates for publication, rejecting candidates, and rejecting all remaining candidates
- Starting a new full-processing run when reprocessing is desired
- Triggering upload reconciliation, explicitly skipping terminal publication attempts, and analytics synchronization

Browser clients never receive direct access to the workflow service, source mount, credential storage, or LangGraph checkpoint tables. Next.js validates operator actions, enforces authentication whenever the UI is exposed beyond loopback, and forwards accepted actions internally. Next.js/Drizzle may write only operator-owned settings, review decisions, and metadata using revision checks. Start, pause, resume, retry, and publication commands go through FastAPI; Python owns processing-state writes and LangGraph mutations. Both services may read shared domain data.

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
- Chronological ordinal, LLM selection reason, hook text, and topical tags
- Provider, model, prompt revision, source chunk, and raw-response artifact provenance
- Boundary and deduplication metadata
- Review state, decision revision, and publication authorization
- Editable, validated YouTube publication metadata
- Selected render preset versions

### `artifacts`

- Artifact type and path
- Checksum
- Producing stage and configuration hash
- Creation and retention metadata

### `workflow_runs` and LangGraph checkpoints

- One source can have many workflow-run records; each explicit start creates a new run and LangGraph thread, while retry/resume continues the same run
- Current status, ready timestamp, execution-attempt count (incremented atomically when a run is claimed), immutable graph version, foreign-keyed configuration snapshot revision, immutable effective-configuration copy with service defaults materialized at creation, current execution-fence token, exact required operator action, pending interrupt-resume payload, and resumable checkpoint reference
- States for runnable, running, waiting-for-review, retryable, user-action-required, failed, and completed workflows
- Stable FIFO selection metadata; the global executor advisory lock is maintained separately by PostgreSQL
- LangGraph-managed checkpoint tables in the dedicated `langgraph` PostgreSQL schema, containing orchestration state only
- No source-of-truth media, approval, upload, or publication data stored exclusively in checkpoints

### `workflow_operation_claims`

- A singleton durable ownership marker for source scans and other media operations that do not have a `workflow_runs` row
- Operation type, current execution-fence token, and claim timestamp
- Removed after a lock-confirmed normal exit; a replacement lock owner observes the marker, waits through the handoff barrier, and then reconciles it

### `workflow_events`

- Workflow run, source, clip, graph node, event type, and timestamp
- Structured progress, errors, retries, pauses, resumptions, approvals, publications, and completion records
- Append-only operator and system audit history shown by the web UI

### `youtube_uploads`

- Clip relationship
- YouTube video ID
- FIFO-ready timestamp plus upload, processing, privacy, reconciliation, and publication state
- Request idempotency metadata

### `analytics_snapshots`

- YouTube video relationship
- Retrieval timestamp
- Available metric values

### `settings`

- Validated current non-secret application configuration and optimistic revision fields for operator writes

### `configuration_snapshots`

- Append-only, complete JSON snapshots of artifact-affecting settings, identified by a monotonically increasing revision
- Every workflow run references one existing snapshot; retries and review resumptions reload that same revision even if current settings later change
- A settings update and its new snapshot are written atomically before that revision may be selected for a new run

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

Artifacts are immutable within a workflow run. Full reprocessing after an input or processing-configuration change creates a new workflow run rather than silently overwriting prior results.

## Reliability and security requirements

- Source mounts remain read-only.
- No automatic source deletion or cleanup.
- No credentials, OAuth tokens, local databases, or generated media committed to Git.
- Provide a restrictive `.gitignore` before credentials or media are introduced.
- Encrypt OAuth refresh tokens at rest or keep them in a protected runtime credential store.
- Keep the OpenAI API key in protected runtime configuration and never store or display it through ordinary settings records.
- Send only transcript text and selection metadata to the hosted selection model; never send source audio, video, frames, or credentials.
- Validate all paths and prevent traversal outside configured mounts.
- Restrict preview endpoints to known artifact IDs.
- Bind the local UI to loopback by default.
- Require authentication before allowing non-loopback deployment.
- Persist a global pause control in PostgreSQL; prevent new processing, scans, and uploads while it is active, and cancel active graph work back to the durable runnable state so global resume continues automatically.
- Enforce one runnable processing operation globally with executor concurrency `1` and a fixed-key session-level PostgreSQL advisory lock held on a dedicated connection.
- Hold the advisory lock for a continuous graph execution and release it only at review/external waits, explicit pause, failure, or completion.
- If the advisory-lock connection is lost, cancel the active operation; a replacement owner must wait through the handoff barrier, reconcile under its newly issued fence token, and reject every stale-owner state transition.
- Atomically record approval as both content approval and publication authorization; require valid metadata before accepting it.
- Enforce the candidate-volume warning and hard ceiling before preview rendering; never silently discard over-limit candidates.
- Record structured audit events for approvals, metadata edits, publications, uploads, retries, and failures.
- Back off on rate limits and network errors.
- Never retry an ambiguous upload until YouTube state has been reconciled.
- Declare made-for-kids and synthetic-media status explicitly through validated configuration.

## Observability

- Structured JSON logs with source, clip, workflow-run, graph-node, and upload IDs
- Stage progress recorded in workflow events
- Native-process health endpoints plus final-deployment container health checks
- Dashboard visibility for stalled, interrupted, or failed workflows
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
- LangGraph state transitions, checkpoint resumption, explicit UI triggering, and FIFO selection of already accepted runnable actions
- Self-loop cursor behavior for `analyzer`, `previewer`, `finalizer`, and `publisher`
- Transcript chunking and overlap coverage
- Structured LLM output validation, word-index resolution, near-duplicate removal, chronological ordering, and safety-ceiling behavior
- Timestamp and word-index resolution
- Candidate-volume warning, hard-ceiling stop, explicit continuation, and absence of silent truncation
- Source-to-workflow-run one-to-many cardinality and immutable graph-version dispatch
- FIFO publication selection
- Idempotency and duplicate-upload prevention
- Settings validation

### Integration tests

- FFmpeg/ffprobe processing against representative fixtures
- Transcription artifact generation
- Crop-path and caption rendering
- PostgreSQL migrations, dedicated LangGraph schema, checkpoint persistence, continuous-run advisory-lock behavior, and workflow-service transactions
- Database write-ownership boundaries, revision conflicts, and FastAPI-coordinated workflow transitions
- Mocked `gpt-5.6-luna` structured responses, malformed-output retries, chunk-boundary candidates, and high-recall candidate preservation
- Internal workflow API authorization, validation, and restart reconciliation
- Web review, metadata editing, clean completion rule, publication authorization, control, and retry state changes
- Mocked YouTube private upload, processing reconciliation, immediate publication, and analytics flows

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

- Run PostgreSQL, the Next.js development server, and the Python workflow service directly on the host against an isolated test database and artifact root.
- Process one owned source from discovery through review.
- Trigger scanning and every workflow transition through the web UI.
- Compare faster-whisper `large-v3` transcripts against reviewed reference transcripts for representative owned audio; record word error patterns and timestamp quality rather than assuming one model is universally best.
- Review whether the LLM finds useful moments throughout the entire source, including chunk boundaries, without imposing a normal candidate-count cap.
- Verify the 50-candidate warning and configurable 200-candidate hard ceiling pause for confirmation without silent truncation.
- Verify candidate previews and approved final renders execute sequentially.
- Verify a workflow waiting for review releases the executor without losing its resumable state.
- Verify an accidentally started second workflow-service instance cannot execute another processing operation concurrently.
- Verify every operator workflow action is available through the web UI without a CLI.
- Upload only to a test channel as private.
- Verify retry behavior cannot create duplicate videos.
- Verify immediate post-approval publication and analytics synchronization in mocks before enabling production credentials; any live publication test requires a dedicated test channel and explicit opt-in.
- After native end-to-end validation passes, run one Docker Compose release smoke test using the same owned fixture and private test channel.

## Implementation phases

### Phase 1: Repository and native development foundations — implemented

- Establish monorepo layout for web, workflow service, shared contracts, and infrastructure.
- Add host-native dependency setup, environment examples, package scripts, and IDE-friendly run configurations for the web and workflow services.
- Document manually starting PostgreSQL, the web UI, and the workflow service without Docker.
- Add PostgreSQL, Drizzle-owned domain migrations, the dedicated `langgraph` checkpoint schema, and the continuous-run singleton executor advisory lock.
- Define database write ownership, revision checks, source-to-run one-to-many cardinality, immutable graph-version dispatch, and the explicit one-source-video `StateGraph`.
- Add the internal FastAPI control and inspection API plus Next.js server-side client.
- Add configuration validation, health checks, logging, and `.gitignore` protections.

### Phase 2: Ingestion and transcription — implemented

- Implement source scanning, hashing, ffprobe inspection, workflow-run state, preparation, faster-whisper transcription, and artifact caching.

### Phase 3: LLM selection, reframing, and captions — implemented

- Implement transcript chunking, sequential `gpt-5.6-luna` Structured Output calls, deterministic span validation and deduplication, boundary alignment, chronological ordering, the candidate-volume guard, scene detection, center crop and MediaPipe single-face tracking, the clean lower-third caption preset, sequential preview rendering, and sequential final rendering.

### Phase 4: Minimal web review — implemented

- Implement Next.js settings, source status, workflow control and history, preview player, transcript and boundary display, editable publication metadata, the clean review-completion rule, approve-and-publish/reject actions, LangGraph interruption and resumption, publication status, and failure display using shadcn/ui.

### Phase 5: YouTube publication — implemented

- Implement OAuth provisioning, private resumable uploads, validated metadata, processing reconciliation, immediate public publication, FIFO backlog handling, duplicate prevention, and explicit skipping of terminal attempts so later clips can continue.

### Phase 6: Analytics — implemented

- Implement metric synchronization, snapshots, per-clip displays, and simple aggregates.

### Phase 7: Hardening and final deployment packaging — implemented; release smoke pending

- Add the golden-media suite, transcription and selection evaluations, GPU configuration, interruption recovery, rate-limit behavior, credential protection, artifact retention controls, and operational documentation.
- Add final-deployment Dockerfiles and Docker Compose services only after the native workflow is working and tested.
- Run a final Compose smoke test; Docker is not part of the ordinary development or automated test loop.

## First-release acceptance criteria

The first release is complete when it can:

- Discover owned media without altering or duplicating it.
- Resume all processing stages from durable LangGraph checkpoints after interruption.
- Produce timestamped local transcripts with documented accuracy evaluation and configurable compute tradeoffs.
- Use `gpt-5.6-luna` to find high-recall interesting spans throughout the transcript, then validate and deduplicate them deterministically without a normal candidate-count cap.
- Pause at the configured candidate warning and hard-ceiling thresholds without silently truncating valid candidates.
- Render stable 9:16 previews with readable, synchronized captions.
- Present every candidate in the minimal web review queue.
- Execute no more than one runnable media-processing operation at a time.
- Release the executor while a workflow waits for review and resume that workflow after a decision.
- Provide every operator action through the web UI without requiring a Greenlight CLI.
- Require explicit web actions to scan and start source workflows; process startup alone performs no media work.
- Allow multiple immutable workflow runs for one source and dispatch each with its recorded graph version.
- Prevent public publication until metadata is valid and the candidate is approved; treat approval as publication authorization.
- Require a decision for every candidate, or an explicit **Reject remaining** action, before review completes.
- Upload each approved clip no more than once.
- Publish approved clips in FIFO order as soon as private upload processing succeeds.
- Reconcile YouTube processing and publication status.
- Synchronize and display basic analytics.
- Run as a documented Docker Compose application.

## Explicitly deferred

- Browser-based timeline editing
- Interactive crop or caption editing
- Clip regeneration or versioned correction workflows
- Additional framing modes and caption presets, including multi-face/active-speaker tracking, YOLO person tracking, stacked or split-screen layouts, manual crop sidecars, karaoke, highlighted-word, and boxed caption styles
- Scheduled or delayed publication, cadence allocation, publishing timezones, minimum spacing, and daily limits
- Multiple operators and role-based permissions
- Multiple YouTube channels
- TikTok, Instagram, or other platform publishing
- Automatic public posting without review
- Language-model candidate ranking, candidate quality scoring, or metadata generation
- Alternative hosted transcript-analysis providers and local transcript-analysis models such as Ollama
- Autonomous agent routing or model-selected tool use
- Parallel candidate rendering or concurrent source-video processing
- A command-line operator interface
- Automatic analytics-driven selection-prompt or model changes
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
