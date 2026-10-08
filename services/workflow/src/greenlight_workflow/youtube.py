from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import anyio
import httpx
from cryptography.fernet import Fernet, InvalidToken

from .config import Settings
from .http_retry import retry_after_seconds
from .repository import WorkflowRepository

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"
YOUTUBE_READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
YOUTUBE_ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
YOUTUBE_ANALYTICS_REQUIRED_SCOPES = {
    YOUTUBE_READONLY_SCOPE,
    YOUTUBE_ANALYTICS_SCOPE,
}
YOUTUBE_SCOPES = (YOUTUBE_SCOPE, *sorted(YOUTUBE_ANALYTICS_REQUIRED_SCOPES))
AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
API_ROOT = "https://www.googleapis.com/youtube/v3"
UPLOAD_ROOT = "https://www.googleapis.com/upload/youtube/v3"
ANALYTICS_ROOT = "https://youtubeanalytics.googleapis.com/v2"


class YouTubeConfigurationError(RuntimeError):
    pass


class YouTubeCredentialError(RuntimeError):
    pass


class YouTubeRequestError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool,
        status_code: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


class CredentialCipher:
    def __init__(self, key: str) -> None:
        try:
            self._fernet = Fernet(key.encode())
        except (ValueError, TypeError) as error:
            raise YouTubeConfigurationError(
                "YOUTUBE_CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key"
            ) from error

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except (InvalidToken, ValueError) as error:
            raise YouTubeCredentialError(
                "The stored YouTube credential cannot be decrypted"
            ) from error


class YouTubeClient:
    def __init__(
        self,
        settings: Settings,
        repository: WorkflowRepository,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(60, read=300))
        self._owns_client = client is None
        self._access_token: str | None = None
        self._access_token_expires_at: datetime | None = None

    @property
    def configured(self) -> bool:
        return bool(
            self._settings.youtube_client_id
            and self._settings.youtube_client_secret.get_secret_value()
            and self._settings.youtube_credential_encryption_key.get_secret_value()
        )

    def _cipher(self) -> CredentialCipher:
        if not self.configured:
            raise YouTubeConfigurationError(
                "YouTube OAuth is not configured in the workflow service"
            )
        return CredentialCipher(self._settings.youtube_credential_encryption_key.get_secret_value())

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def connection_status(self) -> dict[str, Any]:
        connection = await self._repository.get_youtube_connection()
        scopes = list(connection.get("scopes") or []) if connection else []
        return {
            "configured": self.configured,
            "connected": connection is not None,
            "channelId": connection.get("channel_id") if connection else None,
            "channelTitle": connection.get("channel_title") if connection else None,
            "scopes": scopes,
            "analyticsReady": YOUTUBE_ANALYTICS_REQUIRED_SCOPES.issubset(scopes),
            "connectedAt": connection.get("connected_at") if connection else None,
        }

    async def begin_oauth(self) -> str:
        if not self.configured:
            raise YouTubeConfigurationError(
                "Configure the YouTube client ID, client secret, and encryption key first"
            )
        state = secrets.token_urlsafe(32)
        state_hash = hashlib.sha256(state.encode()).hexdigest()
        await self._repository.begin_youtube_oauth(
            state_hash,
            datetime.now(UTC) + timedelta(minutes=10),
        )
        query = urlencode(
            {
                "client_id": self._settings.youtube_client_id,
                "redirect_uri": self._settings.youtube_oauth_redirect_uri,
                "response_type": "code",
                "scope": " ".join(YOUTUBE_SCOPES),
                "access_type": "offline",
                "include_granted_scopes": "true",
                "prompt": "consent",
                "state": state,
            }
        )
        return f"{AUTHORIZATION_ENDPOINT}?{query}"

    async def complete_oauth(self, code: str, state: str) -> dict[str, Any]:
        if not code or not state:
            raise YouTubeCredentialError("The YouTube OAuth callback is incomplete")
        await self._repository.consume_youtube_oauth_state(
            hashlib.sha256(state.encode()).hexdigest()
        )
        response = await self._client.post(
            TOKEN_ENDPOINT,
            data={
                "code": code,
                "client_id": self._settings.youtube_client_id,
                "client_secret": self._settings.youtube_client_secret.get_secret_value(),
                "redirect_uri": self._settings.youtube_oauth_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        payload = self._json(response)
        if response.status_code >= 400:
            raise YouTubeCredentialError(self._error_message(payload, response.status_code))
        refresh_token = payload.get("refresh_token")
        access_token = payload.get("access_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise YouTubeCredentialError(
                "Google did not return an offline refresh token; reconnect with consent"
            )
        if not isinstance(access_token, str) or not access_token:
            raise YouTubeCredentialError("Google did not return an access token")
        channel = await self._channel(access_token)
        raw_scope = payload.get("scope", " ".join(YOUTUBE_SCOPES))
        scopes = raw_scope.split() if isinstance(raw_scope, str) else list(YOUTUBE_SCOPES)
        await self._repository.save_youtube_connection(
            refresh_token_ciphertext=self._cipher().encrypt(refresh_token),
            scopes=scopes,
            channel_id=channel["id"],
            channel_title=channel["title"],
        )
        self._cache_access_token(access_token, payload.get("expires_in"))
        return await self.connection_status()

    async def access_token(self) -> str:
        if (
            self._access_token is not None
            and self._access_token_expires_at is not None
            and self._access_token_expires_at > datetime.now(UTC) + timedelta(seconds=60)
        ):
            return self._access_token
        connection = await self._repository.get_youtube_connection()
        if connection is None:
            raise YouTubeCredentialError("Connect a YouTube channel before publishing")
        refresh_ciphertext = connection.get("refresh_token_ciphertext")
        if not isinstance(refresh_ciphertext, str):
            raise YouTubeCredentialError("The YouTube connection has no refresh token")
        response = await self._client.post(
            TOKEN_ENDPOINT,
            data={
                "client_id": self._settings.youtube_client_id,
                "client_secret": self._settings.youtube_client_secret.get_secret_value(),
                "refresh_token": self._cipher().decrypt(refresh_ciphertext),
                "grant_type": "refresh_token",
            },
        )
        payload = self._json(response)
        token = payload.get("access_token")
        if response.status_code in {408, 409, 429} or response.status_code >= 500:
            self._raise_request(response)
        if response.status_code >= 400 or not isinstance(token, str) or not token:
            raise YouTubeCredentialError(self._error_message(payload, response.status_code))
        self._cache_access_token(token, payload.get("expires_in"))
        return token

    async def create_upload_session(
        self,
        *,
        token: str,
        metadata: Mapping[str, Any],
        file_size: int,
    ) -> str:
        response = await self._client.post(
            f"{UPLOAD_ROOT}/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                **self._authorization(token),
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(file_size),
                "X-Upload-Content-Type": "video/mp4",
            },
            json={
                "snippet": {
                    "title": metadata["title"],
                    "description": metadata["description"],
                    "tags": metadata["tags"],
                    "categoryId": metadata["categoryId"],
                },
                "status": {
                    "privacyStatus": "private",
                    "selfDeclaredMadeForKids": metadata["madeForKids"],
                    "containsSyntheticMedia": metadata["containsSyntheticMedia"],
                },
            },
        )
        if response.status_code >= 400:
            self._raise_request(response)
        location = response.headers.get("location")
        if not location:
            raise YouTubeRequestError(
                "YouTube did not return a resumable upload URL", retryable=True
            )
        return location

    async def query_upload(self, session_uri: str, file_size: int) -> httpx.Response:
        response = await self._client.put(
            session_uri,
            headers={
                "Content-Length": "0",
                "Content-Range": f"bytes */{file_size}",
            },
            content=b"",
        )
        if response.status_code not in {200, 201, 308, 404}:
            self._raise_request(response)
        return response

    async def upload_chunk(
        self,
        *,
        session_uri: str,
        path: Path,
        offset: int,
        chunk_size: int,
        file_size: int,
    ) -> httpx.Response:
        length = min(chunk_size, file_size - offset)
        if length <= 0:
            return await self.query_upload(session_uri, file_size)
        async with await anyio.open_file(path, "rb") as source:
            await source.seek(offset)
            content = await source.read(length)
        end = offset + len(content) - 1
        response = await self._client.put(
            session_uri,
            headers={
                "Content-Length": str(len(content)),
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {offset}-{end}/{file_size}",
            },
            content=content,
        )
        if response.status_code not in {200, 201, 308}:
            self._raise_request(response)
        return response

    async def get_video(self, token: str, video_id: str) -> Mapping[str, Any] | None:
        response = await self._client.get(
            f"{API_ROOT}/videos",
            params={"part": "status,processingDetails,contentDetails", "id": video_id},
            headers=self._authorization(token),
        )
        if response.status_code >= 400:
            self._raise_request(response)
        payload = self._json(response)
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            return None
        item = items[0]
        return item if isinstance(item, Mapping) else None

    async def get_videos(self, token: str, video_ids: Sequence[str]) -> list[Mapping[str, Any]]:
        """Read availability in batches; never infer playback from privacy alone."""
        if not video_ids or len(video_ids) > 50:
            raise ValueError("Availability requests require 1–50 video IDs")
        response = await self._client.get(
            f"{API_ROOT}/videos",
            params={"part": "status,processingDetails,contentDetails", "id": ",".join(video_ids)},
            headers=self._authorization(token),
            timeout=30,
        )
        if response.status_code >= 400:
            self._raise_request(response)
        items = self._json(response).get("items")
        if not isinstance(items, list) or any(
            not isinstance(item, Mapping) or not isinstance(item.get("id"), str) for item in items
        ):
            raise YouTubeRequestError("YouTube returned invalid video data", retryable=True)
        return items

    async def make_public(
        self,
        token: str,
        video_id: str,
        metadata: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        response = await self._client.put(
            f"{API_ROOT}/videos",
            params={"part": "status"},
            headers={**self._authorization(token), "Content-Type": "application/json"},
            json={
                "id": video_id,
                "status": {
                    "privacyStatus": "public",
                    "selfDeclaredMadeForKids": metadata["madeForKids"],
                    "containsSyntheticMedia": metadata["containsSyntheticMedia"],
                },
            },
        )
        if response.status_code >= 400:
            self._raise_request(response)
        return self._json(response)

    async def analytics_report(
        self,
        *,
        token: str,
        video_ids: Sequence[str],
        start_date: str,
        end_date: str,
        metrics: Sequence[str],
    ) -> Mapping[str, Any]:
        response = await self._client.get(
            f"{ANALYTICS_ROOT}/reports",
            params={
                "ids": "channel==MINE",
                "startDate": start_date,
                "endDate": end_date,
                "metrics": ",".join(metrics),
                "dimensions": "video",
                "filters": f"video=={','.join(video_ids)}",
                "maxResults": str(len(video_ids)),
                "sort": "-views",
            },
            headers=self._authorization(token),
        )
        if response.status_code >= 400:
            self._raise_request(response)
        return self._json(response)

    async def _channel(self, access_token: str) -> dict[str, str]:
        response = await self._client.get(
            f"{API_ROOT}/channels",
            params={"part": "snippet", "mine": "true"},
            headers=self._authorization(access_token),
        )
        if response.status_code in {408, 409, 429} or response.status_code >= 500:
            self._raise_request(response)
        if response.status_code >= 400:
            raise YouTubeCredentialError(
                self._error_message(self._json(response), response.status_code)
            )
        payload = self._json(response)
        items = payload.get("items")
        if not isinstance(items, list) or not items or not isinstance(items[0], Mapping):
            raise YouTubeCredentialError("The connected Google account has no YouTube channel")
        item = items[0]
        snippet = item.get("snippet")
        title = snippet.get("title") if isinstance(snippet, Mapping) else None
        if not isinstance(item.get("id"), str) or not isinstance(title, str):
            raise YouTubeCredentialError("YouTube returned an invalid channel response")
        return {"id": item["id"], "title": title}

    @staticmethod
    def acknowledged_bytes(response: httpx.Response) -> int:
        value = response.headers.get("range")
        if not value:
            return 0
        try:
            return int(value.rsplit("-", 1)[1]) + 1
        except (IndexError, ValueError):
            return 0

    @staticmethod
    def response_video_id(response: httpx.Response) -> str | None:
        payload = YouTubeClient._json(response)
        video_id = payload.get("id")
        return video_id if isinstance(video_id, str) and video_id else None

    @staticmethod
    def _authorization(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def _cache_access_token(self, token: str, raw_expires_in: object) -> None:
        expires_in = (
            raw_expires_in
            if isinstance(raw_expires_in, int) and not isinstance(raw_expires_in, bool)
            else 3_600
        )
        self._access_token = token
        self._access_token_expires_at = datetime.now(UTC) + timedelta(seconds=max(60, expires_in))

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError:
            return {}
        return dict(payload) if isinstance(payload, Mapping) else {}

    @staticmethod
    def _error_message(payload: Mapping[str, Any], status_code: int) -> str:
        error = payload.get("error")
        if isinstance(error, Mapping) and isinstance(error.get("message"), str):
            return str(error["message"])
        if isinstance(error, str):
            return error
        return f"YouTube returned HTTP {status_code}"

    @classmethod
    def _raise_request(cls, response: httpx.Response) -> None:
        retryable = response.status_code in {408, 409, 429} or response.status_code >= 500
        raise YouTubeRequestError(
            cls._error_message(cls._json(response), response.status_code),
            retryable=retryable,
            status_code=response.status_code,
            retry_after_seconds=retry_after_seconds(response.headers),
        )
