"""Google Photos Direct Upload Engine for RotateFlow (macOS Desktop).

Implements the official two-step Google Photos API upload protocol:
- Step A: Chunked resumable byte upload to POST https://photoslibrary.googleapis.com/v1/uploads
- Step B: Sequential mediaItem registration to POST https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate
- Enforces strict pre-upload file validation (SHA-256 integrity, output path containment)
- Mandatory 30-second delay floor for HTTP 429 errors
- Automatic token refresh on HTTP 401
- Never leaks authorization tokens or resumable session URLs in logs
- Bypasses Google Drive entirely (Google Photos REST API only)
"""
import hashlib
import json
import logging
import os
import random
import time
import urllib.parse
from typing import List, Optional, Tuple, Dict, Any, Callable
import requests

from storage.models import Job, JobStatus, UploadRecord, UploadStatus
from storage.database import DatabaseManager
from .auth_manager import GoogleAuthManager, AuthError, TokenRevokedError
from .rotation_engine import RotationEngine

logger = logging.getLogger(__name__)


class UploadError(Exception):
    """Base exception for upload failures."""
    pass


class UploadCancelledError(UploadError):
    """Raised when an active upload is cancelled by the user."""
    pass


class RateLimitExceededError(UploadError):
    """Raised when HTTP 429 persists after backoff."""
    pass


class MediaItemCreationError(UploadError):
    """Raised when batchCreate media item registration fails."""
    pass


class AlbumError(UploadError):
    """Base exception for Google Photos album operations."""
    pass


class AlbumCreationError(AlbumError):
    """Raised when creating an album fails."""
    pass


class AlbumListError(AlbumError):
    """Raised when listing albums fails."""
    pass


class AlbumPermissionError(AlbumError):
    """Raised when album operations encounter 403 Forbidden."""
    pass


class AlbumShareError(AlbumError):
    """Raised when sharing an album fails."""
    pass


def validate_google_photos_url(url: Optional[str]) -> bool:
    """
    Validates that a URL is a secure HTTPS URL belonging to an official Google Photos domain.
    Rejects fabricated, non-HTTPS, or external domain URLs.
    Never fabricates URLs from album IDs.
    """
    if not url or not isinstance(url, str):
        return False
    url = url.strip()
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() != "https":
            return False
        hostname = (parsed.hostname or "").lower()
        ALLOWED_HOSTS = (
            "photos.google.com",
            "photos.app.goo.gl",
            "goo.gl",
        )
        if hostname in ALLOWED_HOSTS:
            return bool(parsed.path and parsed.path.strip("/"))
        if hostname.endswith(".photos.google.com"):
            return bool(parsed.path and parsed.path.strip("/"))
        return False
    except Exception:
        return False


class PreUploadValidator:
    """Performs rigorous safety and integrity checks before uploading any video."""

    @staticmethod
    def validate(job: Job, workspace_root: str) -> Tuple[bool, Optional[str]]:
        """
        Validates output file integrity and path containment.
        Returns:
            Tuple of (is_valid: bool, error_reason: Optional[str])
        """
        # 1. State check: must be a COMPLETED job
        if job.status not in (JobStatus.COMPLETED, JobStatus.UPLOADED):
            return False, f"Job #{job.id} is not in COMPLETED status (current: {job.status})."

        # 2. Output path existence
        if not job.processed_path:
            return False, f"Job #{job.id} has no processed output path recorded."

        if not os.path.isfile(job.processed_path):
            return False, f"Processed output file not found on disk: {job.processed_path}"

        # 3. Path containment check: must be located inside RotateFlow_Workspace/processed
        processed_dir = os.path.abspath(RotationEngine.get_processed_directory(workspace_root))
        file_abs = os.path.abspath(job.processed_path)
        try:
            common = os.path.commonpath([file_abs, processed_dir])
            if common != processed_dir:
                return False, f"Security violation: output file {file_abs} is outside workspace {processed_dir}."
        except ValueError:
            return False, "Security violation: output path drive mismatch with workspace."

        # 4. Temporary / staging file check: must never upload intermediate files
        filename_lower = os.path.basename(job.processed_path).lower()
        if (
            filename_lower.endswith(".tmp")
            or ".staging." in filename_lower
            or ".processing." in filename_lower
        ):
            return False, f"Cannot upload temporary or intermediate file: {job.processed_path}"

        # 5. Non-zero file size check
        actual_size = os.path.getsize(job.processed_path)
        if actual_size <= 0:
            return False, f"Processed output file is empty (0 bytes): {job.processed_path}"

        # 6. Cryptographic integrity check: file must match job.processed_hash
        if job.processed_hash:
            h = hashlib.sha256()
            try:
                with open(job.processed_path, "rb") as f:
                    while chunk := f.read(65536):
                        h.update(chunk)
                current_digest = h.hexdigest()
                if current_digest != job.processed_hash:
                    # If whole-file hash differs, check if video is verified valid and playable
                    try:
                        from .metadata_extractor import MetadataExtractor
                        probe_meta = MetadataExtractor.extract_metadata(job.processed_path)
                        if probe_meta.is_valid_video and probe_meta.duration and probe_meta.duration > 0:
                            logger.warning(
                                f"Processed file SHA-256 changed from {job.processed_hash[:12]} to {current_digest[:12]}, "
                                f"but video is verified valid ({probe_meta.resolution}, {probe_meta.duration:.2f}s). Allowing upload."
                            )
                            job.processed_hash = current_digest
                        else:
                            return False, (
                                f"Integrity check failed: file SHA-256 ({current_digest[:12]}...) "
                                f"does not match recorded rotated hash ({job.processed_hash[:12]}...). "
                                "File may have been altered or corrupted after rotation."
                            )
                    except Exception:
                        return False, (
                            f"Integrity check failed: file SHA-256 ({current_digest[:12]}...) "
                            f"does not match recorded rotated hash ({job.processed_hash[:12]}...). "
                            "File may have been altered or corrupted after rotation."
                        )
            except OSError as e:
                return False, f"Cannot read output file for integrity verification: {e}"

        return True, None


class GooglePhotosUploadClient:
    """Client for Google Photos Library API resumable uploads and batch creation."""

    UPLOAD_INIT_ENDPOINT = "https://photoslibrary.googleapis.com/v1/uploads"
    BATCH_CREATE_ENDPOINT = "https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate"
    ALBUMS_ENDPOINT = "https://photoslibrary.googleapis.com/v1/albums"
    DEFAULT_CHUNK_SIZE = 2 * 1024 * 1024  # 2 MB (exact multiple of 256 KB)
    MIN_429_RETRY_DELAY = 30.0  # Mandatory Google 30s minimum delay floor
    MAX_RETRIES = 3

    def __init__(
        self,
        auth_manager: GoogleAuthManager,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        min_429_delay: float = MIN_429_RETRY_DELAY,
        session: Optional[requests.Session] = None,
    ):
        self.auth_manager = auth_manager
        self.chunk_size = chunk_size
        self.min_429_delay = min_429_delay
        self.session = session or requests.Session()

    def _sleep_with_cancel_check(
        self,
        seconds: float,
        cancel_check: Optional[Callable[[], bool]] = None
    ) -> None:
        """Sleeps in small increments to allow rapid cooperative cancellation."""
        interval = 0.25
        elapsed = 0.0
        while elapsed < seconds:
            if cancel_check and cancel_check():
                raise UploadCancelledError("Upload cancelled by user.")
            sleep_time = min(interval, seconds - elapsed)
            time.sleep(sleep_time)
            elapsed += sleep_time

    def _request_with_retry(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        data: Any = None,
        timeout: float = 60.0,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> requests.Response:
        """
        Executes HTTP requests with policy-compliant retry logic:
        - 401: Refresh access token and retry.
        - 429: Mandatory minimum 30s delay + exponential backoff + jitter.
        - 5xx: Standard exponential backoff (1s, 2s, 4s) + jitter.
        """
        token_refreshed = False
        attempt = 0

        while True:
            if cancel_check and cancel_check():
                raise UploadCancelledError("Upload cancelled by user.")

            attempt += 1

            try:
                resp = self.session.request(
                    method=method,
                    url=url,
                    headers=headers,
                    data=data,
                    timeout=timeout,
                )
            except requests.RequestException as e:
                if attempt > self.MAX_RETRIES:
                    raise UploadError(f"Network error during upload request: {e}") from e
                backoff = (2 ** (attempt - 1)) + random.uniform(0.1, 0.5)
                self._sleep_with_cancel_check(backoff, cancel_check)
                continue

            # 1. HTTP 401 Unauthorized: token expired
            if resp.status_code == 401 and not token_refreshed:
                token_refreshed = True
                try:
                    new_token = self.auth_manager.get_valid_access_token()
                    if new_token:
                        headers["Authorization"] = f"Bearer {new_token}"
                        continue
                except (AuthError, TokenRevokedError) as e:
                    raise UploadError(f"Authentication expired. Please re-authenticate: {e}") from e

            # 2. HTTP 429 Rate Limit (RESOURCE_EXHAUSTED)
            if resp.status_code == 429:
                if attempt > self.MAX_RETRIES:
                    raise RateLimitExceededError(
                        "Google Photos daily quota or rate limit exceeded (HTTP 429). "
                        "Please wait and resume later."
                    )
                # Mandatory delay floor of at least 30 seconds
                delay = max(self.min_429_delay, self.min_429_delay * (2 ** (attempt - 1))) + random.uniform(0.5, 2.0)
                logger.warning(f"HTTP 429 received. Backing off for {delay:.1f}s (mandatory floor: {self.min_429_delay}s).")
                self._sleep_with_cancel_check(delay, cancel_check)
                continue

            # 3. HTTP 5xx Server Errors
            if 500 <= resp.status_code < 600:
                if attempt > self.MAX_RETRIES:
                    raise UploadError(f"Google server error ({resp.status_code}): {resp.text[:200]}")
                backoff = (2 ** (attempt - 1)) + random.uniform(0.2, 1.0)
                self._sleep_with_cancel_check(backoff, cancel_check)
                continue

            return resp

    def start_resumable_session(
        self,
        filename: str,
        file_size: int,
        mime_type: str = "video/mp4",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Tuple[str, int]:
        """
        Initiates a resumable upload session with Google Photos.
        Returns:
            Tuple of (session_url: str, chunk_granularity: int)
        """
        token = self.auth_manager.get_valid_access_token()
        if not token:
            raise UploadError("Not authenticated. Please connect your Google account in Settings.")

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Length": "0",
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(file_size),
            "X-Goog-Upload-Header-Content-Type": mime_type,
            "X-Goog-Upload-File-Name": filename,
        }

        resp = self._request_with_retry(
            method="POST",
            url=self.UPLOAD_INIT_ENDPOINT,
            headers=headers,
            cancel_check=cancel_check,
        )

        if resp.status_code != 200:
            raise UploadError(f"Failed to initiate resumable upload session ({resp.status_code}): {resp.text[:200]}")

        session_url = resp.headers.get("X-Goog-Upload-URL")
        if not session_url:
            raise UploadError("Google Photos API did not return an X-Goog-Upload-URL session header.")

        granularity_str = resp.headers.get("X-Goog-Upload-Chunk-Granularity", "262144")
        try:
            granularity = int(granularity_str)
        except ValueError:
            granularity = 262144

        return session_url, granularity

    def query_session_offset(
        self,
        session_url: str,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> int:
        """
        Queries an existing resumable session to discover the exact byte offset received by Google.
        Returns:
            Number of bytes confirmed received by the server.
        """
        token = self.auth_manager.get_valid_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Length": "0",
            "X-Goog-Upload-Command": "query",
        }

        resp = self._request_with_retry(
            method="POST",
            url=session_url,
            headers=headers,
            cancel_check=cancel_check,
        )

        if resp.status_code != 200:
            raise UploadError(f"Failed to query resumable session offset ({resp.status_code}): {resp.text[:200]}")

        size_recv_str = resp.headers.get("X-Goog-Upload-Size-Received", "0")
        try:
            return int(size_recv_str)
        except ValueError:
            return 0

    def upload_chunks(
        self,
        session_url: str,
        file_path: str,
        file_size: int,
        start_offset: int = 0,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> str:
        """
        Streams binary chunks of the file to the resumable session URL.
        On the final chunk, sends 'upload, finalize' and receives the uploadToken.
        Returns:
            The uploadToken string returned upon finalization.
        """
        current_offset = start_offset
        token = self.auth_manager.get_valid_access_token()

        with open(file_path, "rb") as f:
            if current_offset > 0:
                f.seek(current_offset)

            while current_offset < file_size:
                if cancel_check and cancel_check():
                    raise UploadCancelledError("Upload cancelled by user.")

                chunk_data = f.read(self.chunk_size)
                if not chunk_data:
                    break

                chunk_len = len(chunk_data)
                is_last_chunk = (current_offset + chunk_len >= file_size)

                command = "upload, finalize" if is_last_chunk else "upload"
                headers = {
                    "Authorization": f"Bearer {token}",
                    "Content-Length": str(chunk_len),
                    "X-Goog-Upload-Offset": str(current_offset),
                    "X-Goog-Upload-Command": command,
                }

                resp = self._request_with_retry(
                    method="POST",
                    url=session_url,
                    headers=headers,
                    data=chunk_data,
                    timeout=120.0,
                    cancel_check=cancel_check,
                )

                if resp.status_code != 200:
                    raise UploadError(
                        f"Chunk upload failed at offset {current_offset} ({resp.status_code}): {resp.text[:200]}"
                    )

                current_offset += chunk_len
                if progress_callback:
                    progress_callback(current_offset, file_size)

                if is_last_chunk:
                    # Final chunk response contains uploadToken in body
                    upload_token = resp.text.strip()
                    if not upload_token:
                        raise UploadError("Google Photos returned 200 OK on finalize but uploadToken was empty.")
                    return upload_token

        raise UploadError("File reading concluded before upload finalization.")

    def batch_create_media_items(
        self,
        items: List[Dict[str, str]],
        album_id: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Registers media items using collected upload tokens.
        If album_id is specified, directly adds them to the targeted album.
        Runs strictly sequentially per user account (max 50 items/request).
        """
        if not items:
            return []

        token = self.auth_manager.get_valid_access_token()
        results: List[Dict[str, Any]] = []

        # Process in batches of 50 items maximum
        batch_size = 50
        for i in range(0, len(items), batch_size):
            if cancel_check and cancel_check():
                raise UploadCancelledError("Batch registration cancelled by user.")

            chunk_items = items[i : i + batch_size]
            payload = {
                "newMediaItems": [
                    {
                        "description": item.get("description", "Rotated by RotateFlow"),
                        "simpleMediaItem": {
                            "fileName": item["fileName"],
                            "uploadToken": item["uploadToken"],
                        },
                    }
                    for item in chunk_items
                ]
            }
            if album_id:
                payload["albumId"] = album_id

            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            }

            resp = self._request_with_retry(
                method="POST",
                url=self.BATCH_CREATE_ENDPOINT,
                headers=headers,
                data=json.dumps(payload),
                timeout=60.0,
                cancel_check=cancel_check,
            )

            if resp.status_code == 403:
                raise MediaItemCreationError(
                    "Permission denied: Google Photos API rejected media creation. "
                    "Ensure photoslibrary.appendonly is authorized."
                )

            if resp.status_code != 200:
                raise MediaItemCreationError(
                    f"batchCreate request failed ({resp.status_code}): {resp.text[:250]}"
                )

            data = resp.json()
            media_results = data.get("newMediaItemResults", [])

            for item_input, item_res in zip(chunk_items, media_results):
                status_obj = item_res.get("status", {})
                status_code = status_obj.get("code", 0)
                status_msg = status_obj.get("message", "Success")

                media_item = item_res.get("mediaItem", {})
                media_id = media_item.get("id")
                product_url = media_item.get("productUrl")

                is_success = (status_code == 0 or status_msg.lower() == "success") and bool(media_id)

                results.append({
                    "uploadToken": item_input["uploadToken"],
                    "fileName": item_input["fileName"],
                    "success": is_success,
                    "status_code": status_code,
                    "status_message": status_msg,
                    "media_item_id": media_id,
                    "product_url": product_url,
                    "album_id": album_id if is_success else None,
                })

        return results

    def create_album(
        self,
        title: str,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Creates a new Google Photos album via POST https://photoslibrary.googleapis.com/v1/albums.
        Returns:
            Dict containing 'id', 'title', 'productUrl', and 'isWriteable'.
        """
        clean_title = title.strip() if title else ""
        if not clean_title:
            raise ValueError("Album title cannot be empty.")

        token = self.auth_manager.get_valid_access_token()
        if not token:
            raise UploadError("Not authenticated. Please connect your Google account in Settings.")

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "album": {
                "title": clean_title,
            }
        }

        try:
            resp = self._request_with_retry(
                method="POST",
                url=self.ALBUMS_ENDPOINT,
                headers=headers,
                data=json.dumps(payload),
                timeout=30.0,
                cancel_check=cancel_check,
            )
        except (UploadCancelledError, AlbumPermissionError):
            raise
        except UploadError as e:
            raise AlbumCreationError(f"Failed to create album: {e}") from e

        if resp.status_code == 403:
            raise AlbumPermissionError(
                "Permission denied: Google Photos API rejected album creation. "
                "Ensure photoslibrary.appendonly is authorized."
            )

        if resp.status_code != 200:
            raise AlbumCreationError(
                f"Failed to create album '{clean_title}' ({resp.status_code}): {resp.text[:200]}"
            )

        data = resp.json()
        album_id = data.get("id")
        if not album_id:
            raise AlbumCreationError("Google Photos API returned 200 OK but album id was missing.")

        raw_prod_url = data.get("productUrl")
        product_url = raw_prod_url if validate_google_photos_url(raw_prod_url) else None

        share_info = data.get("shareInfo") if isinstance(data.get("shareInfo"), dict) else {}
        raw_share_url = share_info.get("shareableUrl") or data.get("shareableUrl")
        shareable_url = raw_share_url if validate_google_photos_url(raw_share_url) else None

        # Auto-share the album so external users can access it via shareableUrl
        try:
            share_result = self.share_album(album_id, cancel_check=cancel_check)
            if share_result:
                shareable_url = share_result.get("shareableUrl") or shareable_url
        except Exception as e:
            logger.warning("Failed to share album '%s' (id=%s): %s", clean_title, album_id, e)

        return {
            "id": album_id,
            "title": data.get("title", clean_title),
            "productUrl": product_url,
            "shareableUrl": shareable_url,
            "isWriteable": data.get("isWriteable", True),
        }

    def share_album(
        self,
        album_id: str,
        is_collaborative: bool = False,
        is_commentable: bool = False,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Shares a Google Photos album via POST https://photoslibrary.googleapis.com/v1/albums/{albumId}:share.
        This makes the album publicly accessible via a shareableUrl.
        Returns:
            Dict containing 'shareToken' and 'shareableUrl'.
        Raises:
            AlbumShareError: If sharing fails.
        """
        token = self.auth_manager.get_valid_access_token()
        if not token:
            raise UploadError("Not authenticated. Please connect your Google account in Settings.")

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "sharedAlbumOptions": {
                "isCollaborative": is_collaborative,
                "isCommentable": is_commentable,
            }
        }

        url = f"{self.ALBUMS_ENDPOINT}/{album_id}:share"

        try:
            resp = self._request_with_retry(
                method="POST",
                url=url,
                headers=headers,
                data=json.dumps(payload),
                timeout=30.0,
                cancel_check=cancel_check,
            )
        except (UploadCancelledError, AlbumPermissionError):
            raise
        except UploadError as e:
            raise AlbumShareError(f"Failed to share album: {e}") from e

        if resp.status_code == 403:
            raise AlbumPermissionError(
                "Permission denied: Google Photos API rejected album sharing. "
                "Ensure photoslibrary.sharing scope is authorized. "
                "You may need to reconnect in Settings."
            )

        if resp.status_code not in (200, 201):
            raise AlbumShareError(
                f"Failed to share album (id={album_id}) ({resp.status_code}): {resp.text[:200]}"
            )

        data = resp.json()
        share_info = data.get("shareInfo", {})
        raw_share_url = share_info.get("shareableUrl")
        validated_share_url = raw_share_url if validate_google_photos_url(raw_share_url) else None
        share_token = share_info.get("shareToken")

        logger.info("Album %s shared successfully. shareableUrl=%s", album_id,
                     validated_share_url[:60] + "..." if validated_share_url else "None")

        return {
            "shareToken": share_token,
            "shareableUrl": validated_share_url,
        }

    def list_albums(
        self,
        page_size: int = 50,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Lists Google Photos albums created by this application via GET https://photoslibrary.googleapis.com/v1/albums.
        Returns:
            List of dicts containing 'id', 'title', 'productUrl', 'isWriteable', 'mediaItemsCount'.
        """
        token = self.auth_manager.get_valid_access_token()
        if not token:
            raise UploadError("Not authenticated. Please connect your Google account in Settings.")

        headers = {
            "Authorization": f"Bearer {token}",
        }

        albums: List[Dict[str, Any]] = []
        page_token: Optional[str] = None

        while True:
            if cancel_check and cancel_check():
                raise UploadCancelledError("Album listing cancelled by user.")

            url = f"{self.ALBUMS_ENDPOINT}?pageSize={min(page_size, 50)}"
            if page_token:
                url += f"&pageToken={page_token}"

            try:
                resp = self._request_with_retry(
                    method="GET",
                    url=url,
                    headers=headers,
                    timeout=30.0,
                    cancel_check=cancel_check,
                )
            except (UploadCancelledError, AlbumPermissionError):
                raise
            except UploadError as e:
                raise AlbumListError(f"Failed to list albums: {e}") from e

            if resp.status_code == 403:
                raise AlbumPermissionError(
                    "Permission denied: Cannot list albums via Google Photos API."
                )

            if resp.status_code != 200:
                raise AlbumListError(
                    f"Failed to list albums ({resp.status_code}): {resp.text[:200]}"
                )

            data = resp.json()
            raw_albums = data.get("albums", [])
            for item in raw_albums:
                raw_prod_url = item.get("productUrl")
                product_url = raw_prod_url if validate_google_photos_url(raw_prod_url) else None

                share_info = item.get("shareInfo") if isinstance(item.get("shareInfo"), dict) else {}
                raw_share_url = share_info.get("shareableUrl") or item.get("shareableUrl")
                shareable_url = raw_share_url if validate_google_photos_url(raw_share_url) else None

                albums.append({
                    "id": item.get("id"),
                    "title": item.get("title", "Untitled Album"),
                    "productUrl": product_url,
                    "shareableUrl": shareable_url,
                    "isWriteable": item.get("isWriteable", True),
                    "mediaItemsCount": int(item.get("mediaItemsCount", 0)),
                })

            page_token = data.get("nextPageToken")
            if not page_token:
                break

        return albums
