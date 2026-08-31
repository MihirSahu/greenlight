from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from .artifact_store import ArtifactPathError, ArtifactStore
from .config import Settings
from .ingestion import SourceValidationError, sha256_file
from .media_process import MediaCommandError
from .repository import WorkflowRepository, WorkflowRunRecord

PREVIEW_TOKEN_VERSION = 1
PREVIEW_TOKEN_MAX_AGE_SECONDS = 15 * 60


class ArtifactCleanupDisabledError(RuntimeError):
    pass


class ArtifactCleanupPreviewError(RuntimeError):
    pass


@dataclass(frozen=True)
class ArtifactCleanupSummary:
    deletion_enabled: bool
    dry_run: bool
    retention_days: int
    candidate_records: int
    candidate_files: int
    candidate_bytes: int
    deleted_files: int
    pruned_records: int
    missing_files: int
    errors: list[str]
    preview_token: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "deletionEnabled": self.deletion_enabled,
            "dryRun": self.dry_run,
            "retentionDays": self.retention_days,
            "candidateRecords": self.candidate_records,
            "candidateFiles": self.candidate_files,
            "candidateBytes": self.candidate_bytes,
            "deletedFiles": self.deleted_files,
            "prunedRecords": self.pruned_records,
            "missingFiles": self.missing_files,
            "errors": self.errors,
            "previewToken": self.preview_token,
        }


class ArtifactRetentionService:
    def __init__(self, settings: Settings, repository: WorkflowRepository) -> None:
        self._settings = settings
        self._repository = repository
        self._store = ArtifactStore(settings.work_root)
        self._preview_signing_key = secrets.token_bytes(32)

    async def cleanup(
        self,
        *,
        confirm_deletion: bool,
        preview_token: str | None = None,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> ArtifactCleanupSummary:
        if confirm_deletion and not self._settings.artifact_cleanup_enabled:
            raise ArtifactCleanupDisabledError(
                "Artifact deletion is disabled; set ARTIFACT_CLEANUP_ENABLED=true first"
            )
        expected_snapshot = (
            self._decode_preview_token(preview_token) if confirm_deletion else None
        )

        if expected_snapshot is not None:
            async with lock_connection.transaction():
                await self._repository.lock_artifact_paths_for_cleanup(
                    sorted({item[1] for item in expected_snapshot}),
                    lock_connection,
                )
                return await self._cleanup_candidates(
                    confirm_deletion=True,
                    expected_snapshot=expected_snapshot,
                    lock_connection=lock_connection,
                )
        return await self._cleanup_candidates(
            confirm_deletion=False,
            expected_snapshot=None,
            lock_connection=lock_connection,
        )

    async def _cleanup_candidates(
        self,
        *,
        confirm_deletion: bool,
        expected_snapshot: list[list[str]] | None,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> ArtifactCleanupSummary:

        candidates = await self._repository.list_artifact_cleanup_candidates(
            self._settings.artifact_retention_days,
            self._settings.artifact_cleanup_batch_size,
            lock_connection,
        )
        candidate_snapshot = self._candidate_snapshot(candidates)
        if expected_snapshot is not None and candidate_snapshot != expected_snapshot:
            raise ArtifactCleanupPreviewError(
                "Artifact eligibility changed after the preview; preview cleanup again"
            )
        by_path: dict[str, list[WorkflowRunRecord]] = defaultdict(list)
        for candidate in candidates:
            by_path[str(candidate["path"])].append(candidate)

        candidate_bytes = 0
        deleted_files = 0
        pruned_records = 0
        missing_files = 0
        errors: list[str] = []
        for relative_path, records in by_path.items():
            try:
                path = self._store.resolve(relative_path)
            except FileNotFoundError:
                missing_files += 1
                if confirm_deletion:
                    pruned_records += await self._mark_records(
                        records,
                        "artifact_missing",
                        lock_connection,
                    )
                continue
            except (ArtifactPathError, OSError) as error:
                errors.append(f"{relative_path}: {error}")
                continue

            try:
                candidate_bytes += path.stat().st_size
            except OSError as error:
                errors.append(f"{relative_path}: cannot inspect artifact: {error}")
                continue
            if not confirm_deletion:
                continue

            expected_checksums = {str(record["checksum"]) for record in records}
            if len(expected_checksums) != 1:
                errors.append(f"{relative_path}: retained records disagree on checksum")
                continue
            try:
                actual_checksum = await sha256_file(path)
                if actual_checksum not in expected_checksums:
                    errors.append(f"{relative_path}: checksum mismatch; artifact preserved")
                    continue
                path.unlink()
            except (MediaCommandError, OSError, SourceValidationError) as error:
                errors.append(f"{relative_path}: deletion failed: {error}")
                continue
            deleted_files += 1
            pruned_records += await self._mark_records(
                records,
                "retention_policy",
                lock_connection,
            )

        return ArtifactCleanupSummary(
            deletion_enabled=self._settings.artifact_cleanup_enabled,
            dry_run=not confirm_deletion,
            retention_days=self._settings.artifact_retention_days,
            candidate_records=len(candidates),
            candidate_files=len(by_path),
            candidate_bytes=candidate_bytes,
            deleted_files=deleted_files,
            pruned_records=pruned_records,
            missing_files=missing_files,
            errors=errors,
            preview_token=(
                self._encode_preview_token(candidate_snapshot)
                if not confirm_deletion and candidate_snapshot
                else None
            ),
        )

    def _encode_preview_token(self, snapshot: list[list[str]]) -> str:
        payload = json.dumps(
            {
                "artifacts": snapshot,
                "batchSize": self._settings.artifact_cleanup_batch_size,
                "issuedAt": int(time.time()),
                "retentionDays": self._settings.artifact_retention_days,
                "version": PREVIEW_TOKEN_VERSION,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        signature = hmac.new(self._preview_signing_key, payload, hashlib.sha256).digest()
        return f"{self._base64url(payload)}.{self._base64url(signature)}"

    def _decode_preview_token(self, token: str | None) -> list[list[str]]:
        if not token:
            raise ArtifactCleanupPreviewError(
                "A cleanup preview token is required before artifacts can be deleted"
            )
        try:
            payload_part, signature_part = token.split(".", maxsplit=1)
            payload = self._base64url_decode(payload_part)
            signature = self._base64url_decode(signature_part)
            expected_signature = hmac.new(
                self._preview_signing_key, payload, hashlib.sha256
            ).digest()
            if not hmac.compare_digest(signature, expected_signature):
                raise ValueError("invalid signature")
            value = json.loads(payload)
            if not isinstance(value, dict):
                raise ValueError("invalid payload")
            issued_at = value.get("issuedAt")
            if not isinstance(issued_at, int):
                raise ValueError("invalid timestamp")
            age_seconds = time.time() - issued_at
            if age_seconds < 0 or age_seconds > PREVIEW_TOKEN_MAX_AGE_SECONDS:
                raise ArtifactCleanupPreviewError(
                    "The cleanup preview expired; preview cleanup again"
                )
            if (
                value.get("version") != PREVIEW_TOKEN_VERSION
                or value.get("retentionDays")
                != self._settings.artifact_retention_days
                or value.get("batchSize")
                != self._settings.artifact_cleanup_batch_size
            ):
                raise ArtifactCleanupPreviewError(
                    "Cleanup settings changed after the preview; preview cleanup again"
                )
            artifacts = value.get("artifacts")
            if not isinstance(artifacts, list) or not all(
                isinstance(item, list)
                and len(item) == 3
                and all(isinstance(field, str) for field in item)
                for item in artifacts
            ):
                raise ValueError("invalid artifact snapshot")
            return artifacts
        except ArtifactCleanupPreviewError:
            raise
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as error:
            raise ArtifactCleanupPreviewError(
                "The cleanup preview token is invalid; preview cleanup again"
            ) from error

    @staticmethod
    def _candidate_snapshot(candidates: list[WorkflowRunRecord]) -> list[list[str]]:
        return sorted(
            [
                [str(candidate["id"]), str(candidate["path"]), str(candidate["checksum"])]
                for candidate in candidates
            ]
        )

    @staticmethod
    def _base64url(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    @staticmethod
    def _base64url_decode(value: str) -> bytes:
        return base64.b64decode(
            value + "=" * (-len(value) % 4),
            altchars=b"-_",
            validate=True,
        )

    async def _mark_records(
        self,
        records: list[WorkflowRunRecord],
        reason: str,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> int:
        marked = 0
        for record in records:
            if await self._repository.mark_artifact_pruned(
                record,
                reason=reason,
                lock_connection=lock_connection,
            ):
                marked += 1
        return marked
