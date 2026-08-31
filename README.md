# Greenlight

Greenlight is a local-first web application that turns owned long-form media into reviewed and published YouTube Shorts. Development and testing run directly on the host; Docker Compose is reserved for the final packaged deployment.

Phases 1 through 7 are implemented: the repository includes the durable workflow foundation, owned-media ingestion and transcription, high-recall LLM span selection, deterministic candidate validation and volume guards, vertical reframing, burned-in captions, sequential previews, immutable processing-settings revisions, the human review gate, durable YouTube publication, operator-triggered analytics snapshots, resilience controls, golden-media evaluation tooling, and final Docker Compose packaging.

See [plan.md](./plan.md) for the full implementation plan. It is authoritative for the LangGraph node names, responsibilities, loops, and conditional edges.

## Repository layout

```text
apps/web/                  Next.js operator UI and server-side API proxy
packages/contracts/        Runtime-validated TypeScript API contracts
packages/database/         Drizzle schema, migrations, and migration runner
services/workflow/         FastAPI, LangGraph, persistence, and executor
tooling/workflow-bridge/   pnpm bridge for native Python commands
infra/postgres/            Native PostgreSQL setup notes
```

## Prerequisites

- Node.js 22.12 or newer (Node 24 is supported)
- pnpm 11
- Python 3.12
- PostgreSQL 16 or newer
- FFmpeg and ffprobe available on `PATH` (or configured with `FFMPEG_PATH` and `FFPROBE_PATH`)
- An OpenAI API key for transcript-span selection
- A Google Cloud OAuth web client with YouTube Data API v3 and YouTube Analytics API enabled
- On Windows, the [Microsoft Visual C++ runtime required by CTranslate2](https://opennmt.net/CTranslate2/installation.html)

CUDA is not required. Docker is not used for development or ordinary testing.

Production deployment, optional NVIDIA acceleration, backups, retention, upgrades, and the release
smoke procedure are documented in [docs/operations.md](./docs/operations.md). CPU transcription is
the deployment default, source media is mounted read-only, service credentials are mounted as
files, and only the loopback web port is published.

## First-time native setup

From PowerShell in the repository root:

```powershell
Copy-Item .env.example .env
pnpm install
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".\services\workflow[dev]"
```

Create the local PostgreSQL role and database described in [infra/postgres/README.md](./infra/postgres/README.md), update `DATABASE_URL` in `.env`, then apply the domain migration:

```powershell
pnpm db:migrate
```

Drizzle is the only authority for tables in `public`. The workflow service creates and migrates only LangGraph checkpoint tables in the dedicated `langgraph` schema.

## Run development services

Start PostgreSQL yourself, then use separate terminals:

```powershell
pnpm dev:workflow
pnpm dev:web
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000). Starting either service does not register sources or create workflow runs. Accepted work is persisted in `workflow_runs` and dispatched FIFO with global concurrency one; there is no message broker or jobs table.

The web UI has five operator surfaces:

- **Dashboard** scans owned media, starts new workflow runs with the latest immutable configuration revision, shows workflow progress and failures, and links review-ready runs to their review gate.
- **Reviews** streams previews through controlled artifact-ID routes, displays transcript excerpts and selection rationale, edits validated YouTube metadata, and records approve-and-publish or reject decisions. Review cannot complete while any candidate remains pending; **Reject remaining** is the explicit bulk decision.
- **Publications** provisions the single YouTube channel through OAuth, displays the FIFO publication backlog and durable status, links published videos, and exposes retry recovery when operator action is required.
- **Analytics** explicitly synchronizes owner-authorized YouTube metrics, shows current per-clip results and changes since the previous snapshot, and summarizes views, watch time, engagements, and average viewed percentage.
- **Settings** validates transcription, LLM selection, candidate-volume, and rendering controls. Each save appends a new immutable configuration snapshot; existing runs retain the revision they started with.

Approval binds the exact preview artifact ID and checksum, stores publication authorization, and permits the workflow to render and publish the final clip. Final-render registration atomically creates one deterministic publication record. The publisher uploads privately through YouTube's resumable protocol, reconciles processing, and changes privacy to public as soon as processing succeeds.

For YouTube setup, create a Google Cloud OAuth client of type **Web application**, enable YouTube Data API v3 and YouTube Analytics API, and register the exact redirect URI from `YOUTUBE_OAUTH_REDIRECT_URI` (the default is `http://127.0.0.1:3000/api/youtube/oauth/callback`). Set `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`, then generate the at-rest encryption key shown in `.env.example` and set `YOUTUBE_CREDENTIAL_ENCRYPTION_KEY`. Start PostgreSQL, migrate with `pnpm db:migrate`, start both services, and connect the channel from **Publications**. Connections created before Phase 6 must reconnect once to grant `youtube.readonly` and `yt-analytics.readonly`. Refresh tokens and resumable-session URLs are encrypted before database persistence and are never returned to the browser.

Analytics synchronization runs only when the operator selects **Sync analytics**. The workflow service queries published clips in batches, then commits one timestamped snapshot per clip in a single transaction. It stores views, engaged views, likes, comments, shares, estimated watch minutes, average view duration, average viewed percentage, and subscribers gained. Analytics never mutates prompts, model settings, candidate decisions, or render configuration.

Google restricts uploads created by unverified API projects to private visibility until the project passes the required audit. Greenlight records the resulting publication failure as operator action instead of claiming the clip is public.

YouTube processing polls do not sleep while holding the executor lock. Each incomplete upload or reconciliation attempt returns the workflow to the durable FIFO with a future `ready_at`, allowing the lock to be released. Ambiguous resumable-upload responses are reconciled against the existing session before another chunk is sent; an expired session that may already have accepted bytes becomes operator action rather than risking a duplicate. Automated tests use mocked Google and YouTube responses; live private-channel validation remains part of the final end-to-end pass.

Each advisory-lock acquisition carries a PostgreSQL execution-fence token supplied to nodes through LangGraph runtime configuration rather than checkpoint state. Claiming, reconciliation, and fenced terminal transitions use the lock-owning PostgreSQL session. Workflow executions record ownership in `workflow_runs`; source scans record it in `workflow_operation_claims`. After lock loss, a replacement owner waits through the bounded handoff window whenever either durable marker remains, then reconciles it before starting more work. Guarded work that will not cancel by the handoff deadline terminates the service process instead of allowing an unsafe handoff.

The development and production web scripts deliberately bind to `127.0.0.1`. Do not override that binding until operator authentication is implemented; the Phase 1 dashboard and its API proxy are not safe to expose to a LAN or the public internet.

The FastAPI liveness endpoint is `http://127.0.0.1:8000/health/live`; readiness, including PostgreSQL and checkpoint initialization, is `http://127.0.0.1:8000/health/ready`. Tokenless development mode accepts `/v1` requests only with loopback `Host` and, when present, loopback `Origin` headers. Use **Scan owned media** in the web UI to register supported video files, then explicitly start one source. Scanning and workflow media operations share the global singleton lock.

The default transcription model is `large-v3`. Its first run downloads model files into faster-whisper's normal local cache and can be compute-intensive; configure `WHISPER_MODEL=turbo` for a faster tradeoff. Probe, audio, and transcript artifacts are immutable checksum-addressed files under `WORK_ROOT/sources/<source-id>/`. Cache identity includes explicit processor/schema contracts and the installed faster-whisper version, and artifacts are reused only after their configuration hash and checksum match.

Graph `3.0.0` introduced overlapping transcript analysis, preview review, and final rendering. It remains registered as the immutable pre-publication graph for historical checkpoints. New runs use graph `4.0.0`, which preserves that processing contract and adds durable YouTube publication. Set `OPENAI_API_KEY` in `.env`; it is never copied into configuration snapshots or artifacts. Raw Structured Outputs and deterministic validation decisions are retained as immutable artifacts. Candidate selection is chronological and unranked. At the warning threshold, processing pauses for **Preview all** confirmation; when the hard ceiling is exceeded, enter a raised per-run ceiling in the dashboard before continuing.

Preview rendering is sequential. FFmpeg detects scene cuts, generates 9:16 H.264/AAC output, normalizes audio, and burns the fixed clean lower-third ASS caption preset. `FRAMING_MODE=center_crop` is deterministic and requires no extra model. `single_face_tracking` uses the current MediaPipe Tasks API in an isolated worker with smoothing, dead zones, pan limits, scene resets, and center-crop fallback. Download a compatible MediaPipe face-detector `.tflite` model (for example, BlazeFace short range), set `MEDIAPIPE_FACE_DETECTOR_MODEL` to its local path, and then select `FRAMING_MODE=single_face_tracking`. The workflow service rejects that mode at configuration time when the model is absent. Final 1080x1920 renders are created sequentially only after the review interrupt is completed.

The analyzer excludes transcript spans that are not fully covered by the run's checkpointed primary-video timeline. Before any preview or final video is registered, ffprobe verifies that its H.264 video and AAC audio streams both cover the complete expected timeline with the expected dimensions and duration. Approval stores the exact preview artifact ID and checksum; a final render loads only that preview and reuses its checksum-verified scene, framing, and caption artifacts. Single-face tracking analyzes an explicitly mapped, temporary low-resolution proxy of the selected source video stream, so containers with cover art or multiple video streams cannot silently redirect tracking.

## Development commands

```powershell
pnpm check          # TypeScript, Ruff, and strict MyPy
pnpm test           # Vitest and pytest suites
pnpm build          # Production web build and Python bytecode check
pnpm db:check       # Validate Drizzle migration history
pnpm db:generate    # Generate a migration after a schema change
pnpm db:migrate     # Apply domain migrations
pnpm eval:golden services/workflow/evaluations/manifest.local.json
```

VS Code tasks and a Python workflow-service launch configuration are included under `.vscode/`.

## Database write ownership

- Next.js/Drizzle writes operator-owned settings, review decisions, and editable publication metadata.
- Artifact-affecting setting changes also append a complete configuration snapshot; every workflow run is foreign-keyed to one immutable snapshot revision.
- When a run is created, service defaults are merged into that snapshot and copied into the run as its immutable effective configuration, so restarts or environment changes cannot alter resumed processing.
- Python writes processing-owned workflow, transcript, candidate, artifact, upload, publication, and analytics state.
- Start, pause, resume, retry, review-completion, and publication commands pass through FastAPI so domain transitions stay coordinated with LangGraph checkpoints.
- Review completion durably records a pending resume payload before dispatch; the workflow service applies it with a LangGraph `Command(resume=...)` only while the checkpoint has an active interrupt.
- Active pause checks reuse one dedicated autocommit PostgreSQL connection for the duration of the operation.
- Both services may read shared domain data, but they do not independently mutate each other's transition columns.

## Internal API

- `GET /health/live`
- `GET /health/ready`
- `GET /v1/control`
- `PUT /v1/control`
- `GET /v1/sources`
- `GET /v1/configuration/defaults`
- `GET /v1/workflows`
- `GET /v1/workflows/{run_id}`
- `GET /v1/workflows/{run_id}/state`
- `POST /v1/sources/{source_id}/runs`
- `POST /v1/workflows/{run_id}/actions`
- `POST /v1/publications/{upload_id}/actions`
- `POST /v1/sources/scan` (requires `{ "ownershipAcknowledged": true }`)
- `GET /v1/youtube/connection`
- `POST /v1/youtube/oauth/start`
- `POST /v1/youtube/oauth/callback`
- `POST /v1/analytics/sync`
- `POST /v1/maintenance/artifacts/cleanup`

All `/v1` routes are internal and use `X-Greenlight-Token` when a token is configured. Binding the workflow service beyond loopback requires a token of at least 24 characters.

Workflow actions include `confirm_candidate_volume`; its optional `candidateHardCeiling` field raises the guard for that run only. This is an operator authorization to continue, not an artifact-setting mutation.

The global control accepts `{ "processingPaused": true | false }`. It is durable across restarts, prevents new processing and upload claims, and returns active graph work to the runnable backlog until processing is resumed. A terminal publication attempt accepts `{ "action": "skip" }`; the skip is audited and lets later approved clips continue while preserving the failed attempt for inspection.
