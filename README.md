# Greenlight

Greenlight finds the best moments in long videos you own, like podcasts, interviews and talks, and turns them
into captioned vertical clips for YouTube Shorts. A model proposes clips from the transcript, code checks them,
and nothing is published until a person approves it.

<!-- Screenshot or GIF of the review queue goes here. -->

## What it does

1. **Finds sources** in a folder you point it at. You confirm you own the media, and source files are read-only.
2. **Transcribes** each video, locally with faster-whisper by default.
3. **Proposes clips.** A model reads the transcript and suggests every self-contained, interesting span. Code then
   checks durations, snaps boundaries to word edges and removes near-duplicates.
4. **Renders previews** as vertical video with a center or face-tracking crop and burned-in English captions.
5. **Waits for review.** You watch each preview, edit its title, description and tags, and approve or reject it.
6. **Publishes.** Approved clips are rendered, uploaded privately, and made public once YouTube finishes
   processing. Analytics sync when you ask for them.

## How it works

```mermaid
flowchart LR
  A[Source folder] --> B[Transcribe]
  B --> C[Model proposes clips]
  C --> D[Validate and dedupe]
  D --> E[Render previews]
  E --> F{Human review}
  F -->|approve| G[Final render]
  G --> H[Upload and publish]
  H --> I[Analytics]
  F -->|reject| X[Dropped]
```

- **Web app (Next.js):** the only interface, for sources, settings, review, publications and analytics.
- **Workflow service (FastAPI + LangGraph):** runs each video through fixed steps and checkpoints after each one.
- **PostgreSQL:** checkpoints, transcripts, clip candidates, files and publication state.
- **FFmpeg and faster-whisper** run locally. Clip selection, caption translation and clip descriptions send only
  text to the model. Transcription can optionally use OpenAI's Whisper API instead, which sends the audio.

## Design decisions

- **A fixed pipeline, not an autonomous agent.** The model only suggests transcript spans; deterministic code decides
  what's valid.
- **Every step can resume.** Checkpoints in PostgreSQL mean a crash or restart picks up where it stopped, and uploads
  resume instead of starting over.
- **A person approves everything.** The workflow pauses for review, and approval is what authorizes rendering and
  publishing.
- **No silent limits.** If a video yields too many candidates, Greenlight warns and then stops for confirmation
  instead of quietly dropping clips.
- **Settings are frozen per run,** so changing settings mid-run can't alter work already in progress.
- **Secure defaults.** Sources are mounted read-only, credentials are files, YouTube tokens are encrypted, and only
  the local web port is exposed.

## Repository layout

```text
apps/web/                  Next.js operator UI and server-side API proxy
packages/contracts/        Runtime-validated TypeScript API contracts
packages/database/         Drizzle schema, migrations, and migration runner
services/workflow/         FastAPI, LangGraph, persistence, and executor
tooling/workflow-bridge/   pnpm bridge for native Python commands
infra/postgres/            Local PostgreSQL setup (Docker or native)
```

## Running it

You'll need Docker with Compose v2 and an OpenAI API key. Publishing also needs a Google Cloud OAuth client with
the YouTube Data and YouTube Analytics APIs enabled.

- [docs/development.md](./docs/development.md): local setup with Docker Compose or natively, development commands,
  database write ownership and the internal API.
- [docs/operations.md](./docs/operations.md): Linux deployment, GPU acceleration, backups, upgrades and the release
  smoke test.
- [docs/preferred-default-settings.md](./docs/preferred-default-settings.md): recommended settings.
- [docs/plan.md](./docs/plan.md): the original implementation plan.
