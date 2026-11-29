"""Background QThread worker for Google Photos video uploads in RotateFlow."""
import logging
import os
from typing import List, Optional, Dict

from PySide6.QtCore import QThread, Signal

from storage.models import Job, JobStatus, UploadRecord, UploadStatus
from storage.database import DatabaseManager
from .auth_manager import GoogleAuthManager
from .upload_engine import (
    GooglePhotosUploadClient,
    PreUploadValidator,
    UploadError,
    UploadCancelledError,
    RateLimitExceededError,
    MediaItemCreationError,
)

logger = logging.getLogger(__name__)


class UploadWorker(QThread):
    """
    Asynchronous background worker executing sequential resumable uploads to Google Photos.
    Supports cooperative pause/resume at chunk boundaries (preserving exact byte offsets
    and resumable session URLs in SQLite) as well as clean cancellation and retry.
    """
    upload_started = Signal(int, str)              # job_id, filename
    upload_progress = Signal(int, int, int)        # job_id, uploaded_bytes, total_bytes
    upload_status = Signal(int, str)              # job_id, status_message
    upload_finished = Signal(int, bool, str)      # job_id, success, message
    batch_progress = Signal(int, int)             # current_index (1-based), total_jobs
    batch_finished = Signal(int, int)             # success_count, fail_count

    def __init__(
        self,
        db: DatabaseManager,
        auth_manager: GoogleAuthManager,
        workspace_root: str,
        job_ids: List[int],
        album_id: Optional[str] = None,
        upload_client: Optional[GooglePhotosUploadClient] = None,
        job_album_map: Optional[Dict[int, Optional[str]]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.auth_manager = auth_manager
        self.workspace_root = workspace_root
        self.job_ids = list(job_ids)
        self.album_id = album_id
        self.upload_client = upload_client or GooglePhotosUploadClient(auth_manager)
        self.job_album_map = job_album_map
        self._is_cancelled = False
        self._is_paused = False
        self.rate_limited_stopped = False

    def cancel(self) -> None:
        """Requests cooperative cancellation of the active and queued uploads."""
        self._is_cancelled = True

    def pause(self) -> None:
        """Requests cooperative pause while preserving resumable upload offset."""
        self._is_paused = True

    @property
    def was_paused(self) -> bool:
        return self._is_paused

    @property
    def was_cancelled(self) -> bool:
        return self._is_cancelled

    def _check_cancelled(self) -> bool:
        return self._is_cancelled or self._is_paused

    def run(self) -> None:
        """Executes pre-validation, chunked byte upload, and mediaItem registration sequentially."""
        if not self.job_ids:
            self.batch_finished.emit(0, 0)
            return

        success_count = 0
        fail_count = 0
        total_jobs = len(self.job_ids)

        for idx, job_id in enumerate(self.job_ids, 1):
            if self._is_cancelled or self._is_paused:
                break

            self.batch_progress.emit(idx, total_jobs)
            job = self.db.get_job_by_id(job_id)
            if not job:
                fail_count += 1
                continue

            filename = os.path.basename(job.processed_path) if job.processed_path else job.original_filename
            self.upload_started.emit(job.id, filename)
            self.upload_status.emit(job.id, "Validating output file integrity...")

            # 1. Pre-upload safety and integrity validation
            is_valid, reason = PreUploadValidator.validate(job, self.workspace_root)
            if not is_valid:
                err_msg = reason or "Pre-upload validation failed."
                logger.error(f"Validation failed for job #{job.id}: {err_msg}")
                rec = self.db.get_upload_by_job_id(job.id)
                if not rec:
                    self.db.create_upload_record(UploadRecord(
                        job_id=job.id,
                        output_path=job.processed_path or "",
                        original_filename=filename,
                        file_size=0,
                        file_hash=job.processed_hash or "",
                        status=UploadStatus.FAILED,
                        error_message=err_msg,
                    ))
                else:
                    self.db.update_upload_failed(rec.id, err_msg)

                self.upload_finished.emit(job.id, False, err_msg)
                fail_count += 1
                continue

            file_path = job.processed_path
            file_size = os.path.getsize(file_path)
            file_hash = job.processed_hash or ""
            if job.id and hasattr(self.db, "update_job_processed_hash"):
                self.db.update_job_processed_hash(job.id, file_hash)
            target_album_id = (
                self.job_album_map.get(job.id, self.album_id)
                if self.job_album_map is not None
                else self.album_id
            )

            # 2. Get or create UploadRecord in SQLite
            rec = self.db.get_upload_by_job_id(job.id)
            if not rec:
                new_rec = UploadRecord(
                    job_id=job.id,
                    output_path=file_path,
                    original_filename=filename,
                    file_size=file_size,
                    file_hash=file_hash,
                    status=UploadStatus.READY,
                    total_bytes=file_size,
                    album_id=target_album_id,
                )
                created = self.db.create_upload_record(new_rec)
                upload_id = created.id
                rec = created
            else:
                upload_id = rec.id

            if self._is_paused:
                self.db.update_upload_paused(upload_id, rec.uploaded_bytes or 0, file_size)
                self.upload_status.emit(job.id, "Paused")
                break
            if self._is_cancelled:
                self.db.update_upload_cancelled(upload_id)
                self.upload_finished.emit(job.id, False, "Upload cancelled by user.")
                break

            upload_token: Optional[str] = None
            # Reuse upload token directly if bytes already finished in an interrupted/paused registration
            if (
                rec.upload_token
                and rec.status in (UploadStatus.UPLOADED_BYTES, UploadStatus.CREATING_MEDIA_ITEM, UploadStatus.PAUSED)
            ):
                upload_token = rec.upload_token
                self.upload_progress.emit(job.id, file_size, file_size)

            last_sent = rec.uploaded_bytes or 0

            if not upload_token:
                # 3. Check for existing resumable session to resume (supports UPLOADING, READY, PAUSED, FAILED)
                session_url = None
                start_offset = 0

                if (
                    rec.resumable_session_url
                    and rec.status in (UploadStatus.UPLOADING, UploadStatus.READY, UploadStatus.PAUSED, UploadStatus.FAILED)
                ):
                    try:
                        self.upload_status.emit(job.id, "Resuming existing upload session...")
                        start_offset = self.upload_client.query_session_offset(
                            rec.resumable_session_url,
                            cancel_check=self._check_cancelled,
                        )
                        session_url = rec.resumable_session_url
                        last_sent = start_offset
                        logger.info(f"Resuming upload for job #{job.id} at offset {start_offset}/{file_size}")
                    except UploadCancelledError:
                        if self._is_paused:
                            self.db.update_upload_paused(upload_id, last_sent, file_size)
                            self.upload_status.emit(job.id, "Paused")
                        else:
                            self.db.update_upload_cancelled(upload_id)
                            self.upload_finished.emit(job.id, False, "Upload cancelled by user.")
                        break
                    except Exception as e:
                        logger.warning(f"Could not resume session for job #{job.id} ({e}); starting fresh session.")
                        session_url = None
                        start_offset = 0

                # 4. Initiate fresh resumable session if needed
                if not session_url:
                    self.upload_status.emit(job.id, "Initiating Google Photos upload session...")
                    try:
                        session_url, _ = self.upload_client.start_resumable_session(
                            filename=filename,
                            file_size=file_size,
                            cancel_check=self._check_cancelled,
                        )
                        self.db.update_upload_session(upload_id, session_url)
                        start_offset = 0
                        last_sent = 0
                    except UploadCancelledError:
                        if self._is_paused:
                            self.db.update_upload_paused(upload_id, last_sent, file_size)
                            self.upload_status.emit(job.id, "Paused")
                        else:
                            self.db.update_upload_cancelled(upload_id)
                            self.upload_finished.emit(job.id, False, "Upload cancelled by user.")
                        break
                    except RateLimitExceededError as e:
                        err_msg = str(e)
                        self.db.update_upload_failed(upload_id, err_msg)
                        self.upload_finished.emit(job.id, False, err_msg)
                        self.rate_limited_stopped = True
                        fail_count += 1
                        break
                    except Exception as e:
                        err_msg = str(e)
                        self.db.update_upload_failed(upload_id, err_msg)
                        self.upload_finished.emit(job.id, False, err_msg)
                        fail_count += 1
                        continue

                # 5. Stream binary chunks
                self.upload_status.emit(job.id, "Uploading chunks to Google Photos...")
                self.upload_progress.emit(job.id, start_offset, file_size)

                def on_chunk_progress(sent: int, total: int):
                    nonlocal last_sent
                    last_sent = sent
                    self.upload_progress.emit(job.id, sent, total)
                    self.db.update_upload_progress(upload_id, sent, total)

                try:
                    upload_token = self.upload_client.upload_chunks(
                        session_url=session_url,
                        file_path=file_path,
                        file_size=file_size,
                        start_offset=start_offset,
                        progress_callback=on_chunk_progress,
                        cancel_check=self._check_cancelled,
                    )
                except UploadCancelledError:
                    if self._is_paused:
                        self.db.update_upload_paused(upload_id, last_sent, file_size)
                        self.upload_status.emit(job.id, "Paused")
                    else:
                        self.db.update_upload_cancelled(upload_id)
                        self.upload_finished.emit(job.id, False, "Upload cancelled by user.")
                    break
                except RateLimitExceededError as e:
                    err_msg = str(e)
                    self.db.update_upload_failed(upload_id, err_msg)
                    self.upload_finished.emit(job.id, False, err_msg)
                    self.rate_limited_stopped = True
                    fail_count += 1
                    break
                except Exception as e:
                    err_msg = str(e)
                    self.db.update_upload_failed(upload_id, err_msg)
                    self.upload_finished.emit(job.id, False, err_msg)
                    fail_count += 1
                    continue

                # 6. Update SQLite with upload token
                self.db.update_upload_token(upload_id, upload_token)

            # 7. Media Item Registration (batchCreate)
            self.upload_status.emit(job.id, "Registering media item in Google Photos...")
            self.db.update_upload_progress(
                upload_id, file_size, file_size, status=UploadStatus.CREATING_MEDIA_ITEM
            )

            try:
                results = self.upload_client.batch_create_media_items(
                    items=[{"fileName": filename, "uploadToken": upload_token}],
                    album_id=target_album_id,
                    cancel_check=self._check_cancelled,
                )
                if not results:
                    raise MediaItemCreationError("No media item returned from Google Photos API.")

                res = results[0]
                if res.get("success"):
                    media_item_id = res.get("media_item_id", "")
                    product_url = res.get("product_url")
                    self.db.update_upload_completed(
                        upload_id,
                        media_item_id,
                        product_url,
                        album_id=target_album_id,
                    )
                    self.upload_finished.emit(job.id, True, "Upload and registration successful.")
                    success_count += 1
                else:
                    status_msg = res.get("status_message", "Unknown registration failure")
                    self.db.update_upload_failed(upload_id, status_msg)
                    self.upload_finished.emit(job.id, False, status_msg)
                    fail_count += 1
            except UploadCancelledError:
                if self._is_paused:
                    self.db.update_upload_paused(upload_id, file_size, file_size)
                    self.upload_status.emit(job.id, "Paused")
                else:
                    self.db.update_upload_cancelled(upload_id)
                    self.upload_finished.emit(job.id, False, "Upload cancelled by user.")
                break
            except RateLimitExceededError as e:
                err_msg = str(e)
                self.db.update_upload_failed(upload_id, err_msg)
                self.upload_finished.emit(job.id, False, err_msg)
                self.rate_limited_stopped = True
                fail_count += 1
                break
            except Exception as e:
                err_msg = str(e)
                self.db.update_upload_failed(upload_id, err_msg)
                self.upload_finished.emit(job.id, False, err_msg)
                fail_count += 1

        self.batch_finished.emit(success_count, fail_count)
