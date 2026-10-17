# Greenlight

Greenlight is a local-first web application that turns owned long-form media into reviewed and published YouTube Shorts. Local development can run entirely in Docker Compose, including PostgreSQL, the workflow service, FFmpeg, and the web app. The packaged deployment uses a separate Compose configuration for a Linux server.

Phases 1 through 7 are implemented: the repository includes the durable workflow foundation, owned-media ingestion and transcription, high-recall LLM span selection, deterministic candidate validation and volume guards, vertical reframing, burned-in captions, sequential previews, immutable processing-settings revisions, the human review gate, durable YouTube publication, operator-triggered analytics snapshots, resilience controls, golden-media evaluation tooling, and final Docker Compose packaging.

See [plan.md](./plan.md) for the full implementation plan. It is authoritative for the LangGraph node names, responsibilities, loops, and conditional edges.

## Repository layout

```text
apps/web/                  Next.js operator UI and server-side API proxy
packages/contracts/        Runtime-validated TypeScript API contracts
packages/database/         Drizzle schema, migrations, and migration runner
services/workflow/         FastAPI, LangGraph, persistence, and executor
tooling/workflow-bridge/   pnpm bridge for native Python commands
infra/postgres/            Local PostgreSQL setup (Docker or native)
```

## Prerequisites

- Docker Desktop with Compose v2 for containerized local development
- For native development only: Node.js 22.12 or newer, pnpm 11, Python 3.12, PostgreSQL 16 or newer, and FFmpeg with the `ass` filter
- An OpenAI API key for transcript-span selection
- For publication testing, a Google Cloud OAuth web client with YouTube Data API v3 and YouTube Analytics API enabled

CUDA is not required. The local Compose stack uses CPU processing and bind mounts the source, work, and output directories so existing runs keep their files. Native development remains available below.

Production deployment, optional NVIDIA acceleration, backups, retention, upgrades, and the release
smoke procedure are documented in [docs/operations.md](./docs/operations.md). CPU transcription is
the deployment default, source media is mounted read-only, service credentials are mounted as
files, and only the loopback web port is published.

## Containerized local development

Use [compose.local.yaml](./compose.local.yaml) from the repository root. It runs PostgreSQL, database migrations, the Python workflow service with source reload, and the Next.js development server. The workflow image includes FFmpeg and verifies the `ass` caption filter during the build. The source directory is mounted read-only. The PostgreSQL service uses the existing `greenlight-postgres-dev-data` Docker volume. Compose mounts the existing host directories set by `SOURCE_ROOT`, `WORK_ROOT`, and `OUTPUT_ROOT` in `.env`; their defaults are `./sources`, `./work`, and `./output`. These directories must exist, be accessible to Docker Desktop, and must not overlap. The Compose wrapper checks them before starting containers.

Place Compose global options before the subcommand, for example `./scripts/local-compose.sh --env-file .env.custom up --detach --wait`. The wrapper uses the same options for mount validation and startup; configuration overrides after the subcommand are rejected.

For the existing local database and run, stop the native web and workflow terminals with Ctrl+C. Stop the original PostgreSQL container before Compose mounts its data volume:

```bash
docker stop greenlight-postgres-dev
```

Keep the existing container and named volume. Check that `.env` still contains the working `DATABASE_URL`, `WORKFLOW_SERVICE_TOKEN`, and `OPENAI_API_KEY`; do not generate a new database password for an initialized volume. Prepare the container's database URL, password, and service-token files without printing their values:

```bash
python3 scripts/prepare-local-compose.py
./scripts/local-compose.sh config --quiet
./scripts/local-compose.sh build
```

The preparer accepts only the existing local `greenlight` database on port 5432 and requires a non-placeholder service token of at least 24 characters. Its files are under ignored `secrets/local-dev/` with restricted permissions; rerun it if `DATABASE_URL` or `WORKFLOW_SERVICE_TOKEN` changes. The build step does not start the web app, worker, or a run. Once you are ready to start the stack, run:

```bash
./scripts/local-compose.sh up --detach --wait
./scripts/local-compose.sh ps
./scripts/local-compose.sh logs --follow workflow web
```

Open `http://127.0.0.1:3000`. The existing source and run remain in PostgreSQL. For a run stopped by `No such filter: 'ass'`, reload its source page and choose **Retry**; its checkpoint and `work/` files are reused. A `retryable` run does not restart merely because the worker starts. The local stack publishes only loopback ports 3000, 8000, and 5432.

To stop this stack without removing its database volume or host files:

```bash
./scripts/local-compose.sh down
```

To switch back to native development, start the original database container after the Compose stack is down with `docker start greenlight-postgres-dev`. Do not run both PostgreSQL containers against the named volume at once. The production [compose.yaml](./compose.yaml) uses separate named volumes and credentials and does not automatically see these local runs.

### Clean slate for another test

To free disk space or regenerate just one source, use **Sources → Delete clips** and confirm. This removes the source's local previews/final clip files and LangGraph checkpoints and clears its review queue. **Publication records, YouTube links, titles/descriptions/tags, viewing availability, and analytics history are preserved**, together with the small database records they depend on. Analytics sync and viewing checks continue for published videos without local files. Pending uploads are stopped and recorded as skipped; runs with publication history are closed and marked `clips_deleted` so they cannot resume or block a new run. Runs without publication records are removed. The source video, registration, Settings, and reusable processing caches remain; already uploaded YouTube videos are unaffected. If the worker is busy, pause processing from Operations and wait for it to stop before retrying. Then save the desired Settings, click **Start** for the source, and resume processing if paused. Deletion never starts a new run automatically. If file cleanup reports a warning, click **Delete clips** again to retry it. The separate clean-slate script below remains a full history reset.

Run this from the repository root (Docker Desktop must be running):

```bash
./scripts/clean-slate.py
```

The script shows its scope and asks you to type `clean slate`. Use `./scripts/clean-slate.py --dry-run` to validate the configured directories without changing data or services, or `./scripts/clean-slate.py --yes` to skip the prompt.

It stops the local web and workflow containers, starts only the existing PostgreSQL container if needed, deletes all runs, clips, review/publication history, transcripts, checkpoints, and processing caches, and empties `work/` and `output/`. Source videos, source registrations, saved Settings/configuration snapshots, OAuth credentials, database schema, Docker images, and build caches are preserved. Sources return to `registered`. All local Compose containers are left stopped after a successful reset. Videos already uploaded to YouTube are unaffected.

This helper requires Python 3.10+, an initialized default local Compose stack, and the checkout's ordinary `sources/`, `work/`, and `output/` directories. It refuses custom media roots, symlinked roots, tracked output files, and non-default workflow lock/schema settings. Stop native web/workflow terminals first. If a database step fails, generated files are retained; if file cleanup fails after the database transaction commits, fix the reported problem and rerun the script. It never starts the web app or worker, creates runs, or rebuilds images.

For a fresh local database, use this block once instead of the earlier `docker stop` command. It refuses to replace an existing volume or `.env`:

```bash
(
  set -e
  test ! -e .env
  if docker volume inspect greenlight-postgres-dev-data >/dev/null 2>&1; then
    printf '%s\n' 'The local database volume already exists; preserve its existing password.' >&2
    exit 1
  fi
  cp .env.example .env
  chmod 600 .env
  mkdir -p sources work output
  GREENLIGHT_DB_PASSWORD="$(openssl rand -hex 24)"
  GREENLIGHT_SERVICE_TOKEN="$(openssl rand -hex 32)"
  docker volume create greenlight-postgres-dev-data
  sed -i '' "s|^DATABASE_URL=.*|DATABASE_URL=postgresql://greenlight:${GREENLIGHT_DB_PASSWORD}@127.0.0.1:5432/greenlight|" .env
  sed -i '' "s|^WORKFLOW_SERVICE_TOKEN=.*|WORKFLOW_SERVICE_TOKEN=${GREENLIGHT_SERVICE_TOKEN}|" .env
)
```

Set `OPENAI_API_KEY` in `.env` and add a video to `sources/`, then run the preparer and Compose commands above. The first `up` initializes PostgreSQL and applies migrations before starting the workflow and web services.

## Native local setup (alternative)

From a macOS shell in the repository root, install the application dependencies and create the local configuration and media directories. Keep an existing `.env` if you have already configured one:

```bash
sfw pnpm install --frozen-lockfile
python3.12 -m venv .venv
.venv/bin/python -m pip install -e "./services/workflow[dev]"
test -f .env || cp .env.example .env
chmod 600 .env
mkdir -p sources work output
```

On macOS, install an FFmpeg build with the `ass` subtitle filter. Preview and final rendering burn captions into video with this filter; Homebrew's regular `ffmpeg` formula omits it. `ffmpeg-full` is keg-only, so point the workflow at its binaries explicitly:

```bash
brew install ffmpeg-full
FFMPEG_FULL_BIN="$(brew --prefix ffmpeg-full)/bin"
"$FFMPEG_FULL_BIN/ffmpeg" -hide_banner -filters | awk '$2 == "ass" { found = 1; print } END { exit !found }'
sed -i '' "s|^FFMPEG_PATH=.*|FFMPEG_PATH=$FFMPEG_FULL_BIN/ffmpeg|" .env
sed -i '' "s|^FFPROBE_PATH=.*|FFPROBE_PATH=$FFMPEG_FULL_BIN/ffprobe|" .env
```

The filter check must print a line containing `ass` and exit successfully. Installing `libass` alone does not add the filter to an existing FFmpeg binary. If a run already stopped at preview rendering with `No such filter: 'ass'`, restart the workflow service after changing `.env`, reload the source page, and choose **Retry** on that run. Its completed work and checkpoint remain available; do not start a second run.

Put a copy of one video you own in `sources/` for the first trial (replace the example path):

```bash
cp "/absolute/path/to/owned-video.mp4" sources/
```

The scanner accepts `.avi`, `.m4v`, `.mkv`, `.mov`, `.mp4`, `.mpeg`, `.mpg`, `.webm`, and `.wmv`. Source files are read without modification. To use an existing owned-media directory instead, set `SOURCE_ROOT` in `.env` to its absolute path; do not create a symlink from `sources/` to a directory outside the source root.

### PostgreSQL in Docker (local development)

If using Docker Desktop, start it and wait for `docker info` to succeed (skip `open -a Docker` if another Docker engine is already running):

```bash
open -a Docker
docker info
```

When Docker is ready, run this block **once** to create a PostgreSQL 17 container and persistent named volume. The database port is bound only to your Mac's loopback interface. The generated password contains only hexadecimal characters, so it can be placed directly in `DATABASE_URL`. The block stops if the container or volume already exists, and stops before editing `.env` if container creation fails:

```bash
(
  set -e
  test -f .env
  docker info >/dev/null
  if docker container inspect greenlight-postgres-dev >/dev/null 2>&1 ||
     docker volume inspect greenlight-postgres-dev-data >/dev/null 2>&1; then
    printf '%s\n' 'Existing development database found. Reuse its DATABASE_URL; see the recovery instructions below if authentication fails.' >&2
    exit 1
  fi
  GREENLIGHT_DB_PASSWORD="$(openssl rand -hex 24)"
  docker volume create greenlight-postgres-dev-data
  docker run --name greenlight-postgres-dev --detach \
    --restart unless-stopped \
    --publish 127.0.0.1:5432:5432 \
    --volume greenlight-postgres-dev-data:/var/lib/postgresql/data \
    --env POSTGRES_USER=greenlight \
    --env POSTGRES_DB=greenlight \
    --env POSTGRES_PASSWORD="$GREENLIGHT_DB_PASSWORD" \
    --health-cmd 'pg_isready -U greenlight -d greenlight' \
    --health-interval 5s --health-retries 20 \
    postgres:17-bookworm
  sed -i '' "s|^DATABASE_URL=.*|DATABASE_URL=postgresql://greenlight:${GREENLIGHT_DB_PASSWORD}@127.0.0.1:5432/greenlight|" .env
)
```

Wait until `docker inspect` reports `healthy`, then verify password authentication over TCP from inside the container (no host `psql` installation is needed). The health check alone checks readiness and does not validate the password:

```bash
docker inspect --format '{{.State.Health.Status}}' greenlight-postgres-dev
docker exec greenlight-postgres-dev sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "SELECT current_database(), current_user;"'
```

If you already created this container, use `docker start greenlight-postgres-dev` after starting Docker Desktop; its volume and the password recorded in `.env` persist across restarts. Use `docker stop greenlight-postgres-dev` to stop the database after a session. If port 5432 is occupied, use another host port in `--publish` and the same port in `.env`'s `DATABASE_URL`. For native PostgreSQL instead, follow [the alternative setup](./infra/postgres/README.md).

Open `.env` and set `OPENAI_API_KEY` to your API key. Keep the generated `DATABASE_URL`; leave `SOURCE_ROOT=./sources`, `WORK_ROOT=./work`, and `OUTPUT_ROOT=./output` for the directory layout above. For a faster first transcription, you can change `WHISPER_MODEL=large-v3` to `WHISPER_MODEL=turbo`. Leave `FRAMING_MODE=fit_blur`, `TRAILING_FOOTAGE_MS=1500`, and `ARTIFACT_CLEANUP_ENABLED=false` for the first trial. YouTube settings may remain empty until you are ready to test publication with a dedicated test channel.

```bash
nano .env
sfw pnpm db:migrate
```

Drizzle is the only authority for tables in `public`. The workflow service creates and migrates only LangGraph checkpoint tables in the dedicated `langgraph` schema.

#### Recover a password mismatch

The named volume survives container removal. PostgreSQL's Docker image applies `POSTGRES_PASSWORD` only when initializing an empty data directory; recreating the container with an existing volume keeps the database's stored password. Generating a new password and writing it to `.env` can therefore cause `password authentication failed for user "greenlight"` even when the container is healthy.

To sync the local development database password with `.env` while preserving its data, start the existing container and use `psql`'s password prompt:

```bash
docker start greenlight-postgres-dev
docker exec -it greenlight-postgres-dev psql -X -v ON_ERROR_STOP=1 -U greenlight -d greenlight -c '\password greenlight'
```

At both prompts, enter the password between `greenlight:` and `@127.0.0.1` in `.env`'s `DATABASE_URL`. Input is hidden. For the generated hexadecimal password, no URL decoding is needed. This command uses the container's local Unix socket and changes the database role's password; it does not change the container's `POSTGRES_PASSWORD` environment variable.

Then, from the repository root, clear any exported URL so the migration runner reads `.env` and retry:

```bash
unset DATABASE_URL
sfw pnpm db:migrate
```

Restart running web and workflow services after the credentials match so they open new database connections. If the container has been removed but the volume remains, recreate it using the password already recorded in `.env`; keep the existing named volume.

## Run native development services

Start PostgreSQL (`docker start greenlight-postgres-dev` if it is stopped), then use separate terminals from the repository root:

```bash
# Terminal 1
sfw pnpm dev:workflow

# Terminal 2
sfw pnpm dev:web

# Terminal 3, after both services start
curl --fail --show-error http://127.0.0.1:8000/health/ready
curl --fail --show-error http://127.0.0.1:3000/api/health
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000), select **Sources**, choose **Scan source folder**, then start the registered source. Inspect its transcript, proposed clips, captions, and previews in **Reviews**. For a first trial without YouTube, reject each candidate or use **Reject remaining**. **Approve & publish** authorizes final rendering and an attempt to make the video public; use a dedicated test channel for that step. Starting either service does not register sources or create workflow runs. Accepted work is persisted in `workflow_runs` and dispatched FIFO with global concurrency one; there is no message broker or jobs table.

Scanning also reconciles the folder: sources whose video files have been removed
are hidden from Sources and the sample picker after a successful scan. Their clip,
workflow, publication, and analytics history is retained. Restore a file and scan
again to make its source available. If a scan cannot read the entire folder or a
video, missing sources are not hidden; resolve the scan errors and retry.

The web UI provides these operator surfaces:

- **Dashboard** scans owned media, starts new workflow runs with the latest immutable configuration revision, shows workflow progress and failures, and links review-ready runs to their review gate.
- **Reviews** streams previews through controlled artifact-ID routes, displays transcript excerpts and selection rationale, and edits validated YouTube metadata. **Approve & publish** immediately queues that individual clip, even while other clips in the source remain pending. Approved clips from all sources publish in approval order. Approval locks that clip's metadata and exact reviewed preview; it does not approve or reject any other clip. **Complete review** closes the source's review after all decisions are made; **Reject remaining** is an optional bulk decision and is not required to start publishing.
- **Samples** generates exactly one standalone clip with temporary settings, using an existing clip or Auto selection from any registered source. Samples do not change saved configuration revisions, production candidates, review decisions, source status, or publication records.
- **Publications** provisions the single YouTube channel through OAuth, displays the FIFO publication backlog and durable status, links published videos, and exposes retry recovery when operator action is required.
- **Analytics** explicitly synchronizes owner-authorized YouTube metrics, shows current per-clip results and changes since the previous snapshot, and summarizes views, watch time, engagements, and average viewed percentage.
- **Settings** validates transcription, LLM selection, candidate-volume, and rendering controls. Each save appends a new immutable configuration snapshot; existing runs retain the revision they started with.

### Trying settings with a sample clip

The user's preferred clip settings are recorded in [docs/preferred-default-settings.md](./docs/preferred-default-settings.md). This reference records the desired values without changing saved Settings or built-in defaults.

Open **Samples** (`/samples`), select an already registered source, and choose **Existing clip** or **Auto**. Existing clip preserves the selected dialogue, original audio track, and exact clip boundaries; only rendering controls apply. Auto's **Best overall** analyzes the source transcript, validates candidate endings, ranks promising scenes, and compares visual storyboards for the finalists. Candidates whose ending responses cannot be validated are excluded from sample ranking; valid scenes can still produce a sample. Production runs retain their existing endpoint-review retry behavior. **Most action** scans a mapped low-resolution proxy of the entire source, shortlists windows with high local motion after compensating for camera translation, and uses chronological storyboards plus available dialogue to choose one scene. It supports scenes without dialogue. Action detection is a heuristic and visual sampling can miss brief events; it does not guarantee the objectively best scene.

Auto sends transcript excerpts and sampled scene images to the configured OpenAI selection model, which must support image input and Structured Outputs. The first sample may require full-source transcription and analysis. Compatible production transcripts and sample analysis are reused; changing cosmetic rendering settings reuses the selected scene. **Pick another scene** excludes substantial overlap with the displayed sample. Both modes offer **Quick preview** (360×640) and **Final quality** (1080×1920), rendered through the same caption, framing, color, pitch, and branding code used by production clips. Final-quality samples are standalone outputs and never authorize publication.

Edits stay in browser memory until generation. A sample job stores its own settings snapshot under `WORK_ROOT/samples/jobs` for processing and restart recovery; it never saves a Settings revision. Samples share the existing singleton media-processing lock, wait for active work, obey global pause, and resume after an interrupted worker restarts. Temporary endpoint-review and other retryable processing errors receive up to three automatic retries with backoff, reusing validated cached work. Retry delays survive restarts and release the processing lock so other jobs can run; permanent errors and exhausted retries appear as failed samples. `WORKFLOW_EXECUTOR_ENABLED` must be enabled. Completed and failed samples can be deleted from this page; deletion removes the sample record and its render files. Checksum-verified transcripts, selection responses, rankings, and visual scan caches remain under `WORK_ROOT/samples` for reuse and are separate from production artifact retention. Sample generation requires the same FFmpeg `ass` filter as production rendering. No database migration or new dependency is required.

New runs generate and save English scene titles, descriptions, and tags during preview processing, before the run reaches **Reviews**. Opening a clip does not trigger generation. The workflow service sends the video name (cleaned from the source filename) and that clip’s subtitle excerpt to OpenAI using `METADATA_MODEL` (default `gpt-5.6-luna`, frozen when the run is created). All generated publication fields are in English regardless of the source language, with proper names romanized. The original audio and transcript are preserved. Each result is cached under `WORK_ROOT/scene-metadata` to reuse it on retries; provider failures pause or defer processing through the workflow's normal error handling. Existing runs retain their recorded processing policy. To generate or replace metadata on an existing pending clip, choose **Regenerate English metadata** and confirm; transcription and preview rendering do not need to be repeated. Saved text stays editable and is never automatically replaced. Generating metadata does not approve or publish a clip. On desktop, the queue, preview, and decision panels scroll independently.

Approval binds the exact preview artifact ID and checksum, stores publication authorization, and creates one deterministic publication record before final rendering. A separate, fenced worker renders and publishes one approved clip at a time, independently of its source's review checkpoint. Its durable queue spans sources and follows approval time, including during rendering and temporary backoff. A publication requiring operator attention does not block the remaining queue; Retry and Skip act only on that clip. The publisher uploads privately through YouTube's resumable protocol, reconciles processing, and changes privacy to public as soon as processing succeeds. New source runs use graph v5; a v4 run paused at its review gate switches to v5 when individually approved. Existing v4 runs already finalizing or publishing keep their recorded batch workflow.

**Upload success and viewing availability are separate.** Publications shows the upload/publication receipt alongside **Checking**, **No restriction reported**, **Restricted by country**, **Blocked worldwide**, **Private**, **Processing**, **Unavailable**, or **Unknown**. A public privacy setting does not guarantee that viewers can play a video. Country restrictions include allow/block lists, with last-checked time and a **Refresh status** control (limited to once every 30 seconds per clip). **View in YouTube Studio** opens the authoritative claim details. The Data API does not establish a video's claim status or the channel's strike status; both remain unknown. Missing videos are labelled unavailable without guessing whether they were deleted or taken down.

A separate worker task checks published videos in batches of up to 50, including completed historical runs: every two minutes during the first hour, hourly during the first day, then daily. It respects global pause and disabled execution. Provider failures show Unknown, preserve the last successful check timestamp, and use exponential backoff plus Retry-After. Checks update only viewing observations, never upload/graph state, so restricted clips do not block the remaining upload queue. The Publications page refreshes displayed receipts every 30 seconds while visible.

This feature requires migration `0011_youtube_viewing_availability`; rebuild the images and run the usual local Compose startup command to apply it before loading the updated services. No new Google scopes or credentials are required.

For YouTube setup, create a Google Cloud OAuth client of type **Web application**, enable YouTube Data API v3 and YouTube Analytics API, and register the exact redirect URI from `YOUTUBE_OAUTH_REDIRECT_URI` (the default is `http://127.0.0.1:3000/api/youtube/oauth/callback`). Set `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`, then generate the at-rest encryption key shown in `.env.example` and set `YOUTUBE_CREDENTIAL_ENCRYPTION_KEY`. Start PostgreSQL, migrate with `sfw pnpm db:migrate`, start both services, and connect the channel from **Publications**. Connections created before Phase 6 must reconnect once to grant `youtube.readonly` and `yt-analytics.readonly`. Refresh tokens and resumable-session URLs are encrypted before database persistence and are never returned to the browser.

Analytics synchronization runs only when the operator selects **Sync analytics**. The workflow service queries published clips in batches, then commits one timestamped snapshot per clip in a single transaction. It stores views, engaged views, likes, comments, shares, estimated watch minutes, average view duration, average viewed percentage, and subscribers gained. Analytics never mutates prompts, model settings, candidate decisions, or render configuration.

Google restricts uploads created by unverified API projects to private visibility until the project passes the required audit. Greenlight records the resulting publication failure as operator action instead of claiming the clip is public.

YouTube processing polls do not sleep while holding the executor lock. Each incomplete upload or reconciliation attempt returns the workflow to the durable FIFO with a future `ready_at`, allowing the lock to be released. Ambiguous resumable-upload responses are reconciled against the existing session before another chunk is sent; an expired session that may already have accepted bytes becomes operator action rather than risking a duplicate. Automated tests use mocked Google and YouTube responses; live private-channel validation remains part of the final end-to-end pass.

Each advisory-lock acquisition carries a PostgreSQL execution-fence token supplied to nodes through LangGraph runtime configuration rather than checkpoint state. Claiming, reconciliation, and fenced terminal transitions use the lock-owning PostgreSQL session. Workflow executions record ownership in `workflow_runs`; source scans record it in `workflow_operation_claims`. After lock loss, a replacement owner waits through the bounded handoff window whenever either durable marker remains, then reconciles it before starting more work. Guarded work that will not cancel by the handoff deadline terminates the service process instead of allowing an unsafe handoff.

Native web scripts bind to `127.0.0.1`. In Compose, the web process listens inside its container while the host port is published only on `127.0.0.1`. Keep the host binding on loopback until operator authentication is implemented; the dashboard and its API proxy are not safe to expose to a LAN or the public internet.

The FastAPI liveness endpoint is `http://127.0.0.1:8000/health/live`; readiness, including PostgreSQL and checkpoint initialization, is `http://127.0.0.1:8000/health/ready`. Tokenless development mode accepts `/v1` requests only with loopback `Host` and, when present, loopback `Origin` headers. Use **Scan source folder** in the web UI to register supported video files, then explicitly start one source. Scanning and workflow media operations share the global singleton lock.

Transcription defaults to local faster-whisper with `large-v3`. Its first run downloads model files into faster-whisper's normal local cache and can be compute-intensive; configure `WHISPER_MODEL=turbo` for a faster tradeoff. In **Settings → Transcription**, choose **Local · faster-whisper** or **OpenAI · Whisper API**, then save. Provider changes apply to newly started workflows; existing runs retain their original provider and model. Local model, compute-device, precision, and beam-size controls appear only for local transcription. Settings remembers the last local model when switching providers; older OpenAI settings use the workflow service's configured local default when switching back.

Local transcription currently requires `av>=18.1,<19`: PyAV 19 removed an audio-decoder argument used by faster-whisper 1.2.x. Container builds exercise the actual decoder with an in-memory WAV, without downloading or loading a model. If an older image fails with `open() got an unexpected keyword argument 'metadata_errors'`, rebuild it with `./scripts/local-compose.sh build workflow`, then apply it with `./scripts/local-compose.sh up --detach --wait`. To switch that failed source to the OpenAI API instead, save the provider in Settings, use **Delete clips**, and start a new run; **Retry** retains the old run's local provider.

The OpenAI option uses `whisper-1` and the workflow service's existing `OPENAI_API_KEY` (or `OPENAI_API_KEY_FILE` in deployment). It sends extracted audio to OpenAI and incurs transcription charges in addition to transcript-analysis charges. Word timestamps are retained for clip selection and captions. Long audio is submitted sequentially as bounded WAV chunks below the API's 25 MB limit, with boundary padding and timestamps mapped back to the source timeline. Completed chunk responses are cached so retries can resume without resubmitting them. Temporary API failures defer the workflow; invalid credentials require operator action. Saving the OpenAI provider is rejected when the workflow service has no API key.

Probe, audio, and transcript artifacts are immutable checksum-addressed files under `WORK_ROOT/sources/<source-id>/`. Transcription caches distinguish the provider and model. Existing local transcript cache identities remain compatible; the local cache includes the installed faster-whisper version. Artifacts are reused only after their configuration hash and checksum match.

Graph `3.0.0` introduced overlapping transcript analysis, preview review, and final rendering. It remains registered as the immutable pre-publication graph for historical checkpoints. Graph `4.0.0` added durable YouTube publication after source review. New runs use graph `5.0.0`, which keeps source preparation and review separate from the individual publication queue. Set `OPENAI_API_KEY` in `.env`; it is never copied into configuration snapshots or artifacts. Raw Structured Outputs and deterministic validation decisions are retained as immutable artifacts. Candidate selection is chronological and unranked. At the warning threshold, processing pauses for **Preview all** confirmation; when the hard ceiling is exceeded, enter a raised per-run ceiling in the dashboard before continuing.

Preview rendering is sequential. FFmpeg detects scene cuts, generates 9:16 H.264/AAC output, normalizes audio, and burns the fixed clean lower-third ASS caption preset. `FRAMING_MODE=fit_blur` (the default for fresh configurations) preserves the complete source image over a blurred, enlarged background. Subtitles are composited last, in the same lower-third position. `center_crop` defaults to 75% zoom (25% zoom-out from the previous tight crop), showing about one-third more scene width for landscape sources. Selecting **Center crop** in Settings reveals a **Zoom** slider from 50% (wider) to 100% (the original tight crop). The setting is stored as `centerCropScale`, with `CENTER_CROP_SCALE=0.75` supplying the default for fresh configurations. It keeps a larger subject than Full frame, with blurred bands filling the remaining 9:16 canvas. It requires no extra model. The zoom is saved with new runs and their preview framing; historical runs and approved previews retain their recorded crop. `single_face_tracking` uses the current MediaPipe Tasks API in an isolated worker with smoothing, dead zones, pan limits, scene resets, and center-crop fallback. Download a compatible MediaPipe face-detector `.tflite` model (for example, BlazeFace short range), set `MEDIAPIPE_FACE_DETECTOR_MODEL` to its local path, and then select `FRAMING_MODE=single_face_tracking`. The workflow service rejects that mode at configuration time when the model is absent. Final 1080x1920 renders are created sequentially as individual clips are approved; other candidates can remain pending in review.

New runs also check each selected ending with the configured selection model. The check reads the selected dialogue plus up to 40 following words from the full transcript, within 10 seconds and the maximum clip duration. It keeps or extends to the nearest complete thought; unavailable completions are rejected with a reason in the candidate manifest. Validated endpoint decisions are cached by transcript, bounds, model, and prompt version. Provider failures defer the run for retry.

**Trailing footage** in Settings adds up to 1.5 seconds after the selected dialogue (0–3 seconds, stored as `trailingFootageMs`; the environment default is `TRAILING_FOOTAGE_MS=1500`). It stops at the next unselected word, a detected scene cut, audio/video coverage, or the maximum duration. The extra time is original footage and audio. Only selected dialogue is captioned, and the resulting interval is saved before previews are rendered.

**Scene flip probability** (0–100%, default 0/off) and **Audio pitch** (−3 to +3 semitones, in 0.5 steps, default 0/off) are under **Settings → Preview & captions**. Save before clicking **Start** on a source. Both apply to new runs only. Environment defaults are `SCENE_FLIP_PROBABILITY=0` and `AUDIO_PITCH_SEMITONES=0`; existing explicit Settings take precedence.

With flipping enabled, a source-wide FFmpeg scan at up to 640 pixels wide finds shot boundaries. It runs only inside a user-started source workflow, never on folder scanning, page load, Settings save, or service startup. Compatible cuts are cached by source checksum, selected video stream/timeline, threshold, and detector version. Every shot gets an independent choice using the run ID as a durable random seed: 0% never flips, 100% always flips, and intermediate percentages are probabilities rather than exact quotas. Overlapping clips share the same choices. Flipping is applied after framing and before generated subtitles; any text already embedded in the source image will also be mirrored.

Pitch applies uniformly to the entire selected audio track, including voices, music and effects. FFmpeg's `rubberband` filter changes pitch while preserving tempo, followed by the existing loudness normalization. Both Docker image variants verify that this filter is available at build time. Native FFmpeg installations need `rubberband` support to use nonzero pitch. Previews persist an immutable effects manifest; approved final renders reuse its exact flip intervals and pitch without rescanning or rerolling. Original files, transcription, existing previews, and existing review decisions are unchanged.

**Transparent color overlay** adds a full-canvas tint using a color picker and **Overlay opacity** (0–50%, default 0/off). **Color filter** offers None (default), Warm, Cool, Vivid, and Black & white, with **Filter strength** from 0–100%. A zero strength leaves colors unchanged. You can combine a filter and overlay; the filter runs first, then the overlay, then generated subtitles so their appearance is preserved. These settings are under **Settings → Preview & captions** and apply only to new runs after saving. Final renders reuse the approved preview's frozen effects, even if Settings change. No extra scene scan or external API is needed for these effects. Environment defaults are `OVERLAY_COLOR=#000000`, `OVERLAY_OPACITY=0`, `COLOR_FILTER=none`, and `COLOR_FILTER_STRENGTH=100`. Existing saved settings take precedence; existing runs keep their original effects version.

**Title and branding**, under **Settings → Preview & captions**, provides independent **Show title banner** and **Show Cherbi watermark** toggles (both default off). The banner reserves a black header above the footage with bold white text and a red underline; the output stays 9:16, without stretching the footage. Titles longer than 48 characters or eight words are rewritten into a shorter English banner title using the run's frozen metadata model, then the lettering is sized to fit. The full publication title is preserved. Validated rewrites are cached under `WORK_ROOT/banner-titles`; provider failures follow the workflow retry/action-required flow. The watermark combines outlined italic Cherbi lettering with the supplied transparent cherry icon in the lower right, below generated subtitles. Docker images install DejaVu fonts for consistent branding text. Both additions run after visual effects and apply only to new runs after saving Settings. Approved final renders reuse the exact banner, icon and branding sidecars from the reviewed preview. Review shows the baked-in banner text; editing publication metadata does not re-render or change that banner. Existing runs and previews retain their recorded behavior. Optional environment defaults are `TITLE_BANNER_ENABLED=false` and `CHERBI_WATERMARK_ENABLED=false`; explicit saved Settings take precedence.

New runs preserve the selected source audio track (including non-English audio) and burn **English subtitles**. Each clip's caption cues are checked with the configured selection model, preserving English dialogue and translating other languages while keeping their original timestamps; the source-language transcript remains available for selection and cache reuse. This adds a cached caption request even for English transcripts, since a source can contain multiple languages. Translations are validated and cached, and translation failures follow the workflow retry flow rather than falling back to untranslated captions. Final videos reuse the exact caption artifact from the approved preview. The Source language field in Settings describes the input speech, not the desired subtitle language; leave it blank for automatic detection.

New previews and final renders encode the original audio as **stereo AAC-LC at 48 kHz**, downmixing surround sources to retain center-channel dialogue in browser playback. Existing previews may contain six-channel AAC at 96 kHz from the previous encoder settings; these artifacts are not rewritten automatically.

These changes apply only to newly created runs. Existing runs retain their recorded selection/rendering behavior, previews, and review decisions; compatible transcription caches remain reusable. Existing explicit Settings are preserved. After rebuilding and restarting the services yourself, open **Settings**, under **Preview & captions → Video framing**, choose **Full frame + blurred background**, set **Trailing footage** to **1.5 seconds**, and save before starting a new run. No regeneration of an existing run is triggered by saving Settings. Real-media visual acceptance requires that new, user-started run.

The analyzer excludes transcript spans that are not fully covered by the run's checkpointed primary-video timeline. Before any preview or final video is registered, ffprobe verifies that its H.264 video and AAC audio streams both cover the complete expected timeline with the expected dimensions and duration. Approval stores the exact preview artifact ID and checksum; a final render loads only that preview and reuses its checksum-verified scene, framing, and caption artifacts. Single-face tracking analyzes an explicitly mapped, temporary low-resolution proxy of the selected source video stream, so containers with cover art or multiple video streams cannot silently redirect tracking.

## Development commands

```bash
sfw pnpm check          # TypeScript, Ruff, and strict MyPy
sfw pnpm test           # Vitest and pytest suites
sfw pnpm build          # Production web build and Python bytecode check
sfw pnpm db:check       # Validate Drizzle migration history
sfw pnpm db:generate    # Generate a migration after a schema change
sfw pnpm db:migrate     # Apply domain migrations
sfw pnpm eval:golden services/workflow/evaluations/manifest.local.json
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
- `POST /v1/publications/{upload_id}/availability/refresh`
- `POST /v1/sources/scan` (requires `{ "ownershipAcknowledged": true }`)
- `GET /v1/youtube/connection`
- `POST /v1/youtube/oauth/start`
- `POST /v1/youtube/oauth/callback`
- `POST /v1/analytics/sync`
- `POST /v1/maintenance/artifacts/cleanup`

All `/v1` routes are internal and use `X-Greenlight-Token` when a token is configured. Binding the workflow service beyond loopback requires a token of at least 24 characters.

Workflow actions include `confirm_candidate_volume`; its optional `candidateHardCeiling` field raises the guard for that run only. This is an operator authorization to continue, not an artifact-setting mutation.

The global control accepts `{ "processingPaused": true | false }`. It is durable across restarts, prevents new processing and upload claims, and returns active graph work to the runnable backlog until processing is resumed. A terminal publication attempt accepts `{ "action": "skip" }`; the skip is audited and preserves the failed attempt for inspection. Individual publications also accept `{ "action": "retry" }` without restarting the source's review or other clips.
