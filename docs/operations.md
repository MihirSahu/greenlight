# Production operations

Docker Compose is the production packaging path. Local development and automated tests continue to
run directly on the host, as described in the root README.

## First deployment

Requirements: Docker Engine with Compose v2, an existing owned-media source directory, and enough
disk for PostgreSQL, model downloads, previews, and final renders.

1. Generate protected local files:

   ```powershell
   ./scripts/New-DeploymentSecrets.ps1
   ```

   The generator removes inherited repository permissions from the secrets directory and grants
   access only to the invoking Windows user, Local System, and local Administrators. Run it as the
   same account that will manage the deployment.

2. Put the OpenAI key in `secrets/openai_api_key.txt`. YouTube is optional; to enable it, set
   `YOUTUBE_CLIENT_ID` in the shell and put the matching client secret in
   `secrets/youtube_client_secret.txt`. Keep the generated encryption key unchanged after OAuth
   credentials have been stored.
3. Set the absolute source directory and start the CPU deployment:

   ```powershell
   $env:SOURCE_ROOT = "D:\Media\owned-sources"
   docker compose config --quiet
   docker compose build
   docker compose up --detach --wait
   ```

The dashboard is available only on `http://127.0.0.1:3000` by default. PostgreSQL and the workflow
control API are not published to the host. The source bind mount is read-only; workflow artifacts,
outputs, model downloads, and PostgreSQL use separate named volumes.

## NVIDIA GPU transcription

Install a compatible NVIDIA driver and NVIDIA Container Toolkit, then use the opt-in override:

```powershell
$env:SOURCE_ROOT = "D:\Media\owned-sources"
docker compose --file compose.yaml --file compose.gpu.yaml up --detach --build --wait
```

The override requests one NVIDIA GPU and changes faster-whisper to CUDA with `float16`. CPU remains
the default deployment. Confirm CUDA visibility with
`docker compose exec workflow nvidia-smi` before processing long media.

For `single_face_tracking`, mount the detector model into the workflow container with a local
Compose override and set `MEDIAPIPE_FACE_DETECTOR_MODEL` to that container path (for example,
`/models/face-detector.tflite`). Host paths are not valid model paths inside the container.

## Health, logs, and shutdown

```powershell
docker compose ps
docker compose logs --follow --tail 200 workflow web
Invoke-WebRequest http://127.0.0.1:3000/api/health
docker compose stop
```

Compose gives the workflow service 45 seconds to cancel and reap media process groups. On Windows,
native media descendants are also contained by a service-owned kill-on-close Job Object. Use normal
`docker compose stop` during maintenance; do not force-kill the container unless the host itself is
failing.

## Backup and restore

Back up PostgreSQL before upgrades and back up the `work-data` volume when previews or final
artifacts must survive host loss:

```powershell
docker compose exec -T postgres pg_dump -U greenlight -d greenlight -Fc > greenlight.dump
```

Restore into a stopped, empty replacement database with `pg_restore`. The database contains
immutable run configuration, audit history, artifact checksums, reviews, OAuth credentials
encrypted by `youtube_encryption_key.txt`, and publication state. Restore that encryption key with
the database or reconnect YouTube. Source media is external and must be backed up independently.

## Retention

Artifact deletion is off by default. Set `ARTIFACT_CLEANUP_ENABLED=true` and optionally
`ARTIFACT_RETENTION_DAYS` before starting Compose. In Settings, run **Preview cleanup** first. The
confirmation is cryptographically bound to that exact preview for 15 minutes; if eligibility changes,
preview again. The service only considers unreferenced artifacts belonging to terminal runs, locks
shared artifact paths against concurrent approval, verifies each checksum, deletes in bounded
batches, and retains database tombstones and audit events. It never deletes source media. Keep
deletion disabled if artifacts are managed by external storage lifecycle rules.

## Upgrade and rollback

1. Create a database backup.
2. Pull the desired source revision and run `docker compose build`.
3. Run `docker compose up --detach --wait`. The one-shot migrator completes before either app starts.
4. Inspect health and logs, then run the smoke script.

Database migrations are forward-only. Roll application images back only when the older revision is
compatible with the migrated schema; otherwise restore the pre-upgrade database and matching secret
files.

## Release smoke

The smoke script validates Compose, builds images, waits for health, and checks the loopback web
endpoint. It does not scan, transcribe, publish, delete, or stop the deployment:

```powershell
./scripts/Test-ComposeDeployment.ps1 -SourceRoot "D:\Media\owned-sources"
```

Use `-Gpu` for the NVIDIA overlay or `-SkipBuild` when the exact images were already built. After
the automated smoke, run the golden-media evaluator and complete its required human visual review.
