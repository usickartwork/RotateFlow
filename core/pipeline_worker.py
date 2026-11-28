"""Asynchronous background worker for staging and metadata analysis in RotateFlow."""
import os
from typing import List, Optional
from PySide6.QtCore import QThread, Signal
from storage.database import DatabaseManager
from storage.models import Job, JobStatus, RotationConfidence
from .staging_engine import StagingEngine, StagingResult
from .metadata_extractor import MetadataExtractor, MediaMetadata
from .rotation_engine import RotationEngine, RotationResult


class PipelineWorker(QThread):
    """Worker thread running verified file staging, deep metadata analysis, and lossless rotation."""

    job_started = Signal(int, str)                # job_id, stage_name
    job_progress = Signal(int, int, int)          # job_id, current_bytes, total_bytes
    batch_progress = Signal(int, int, str)        # current_index (1-based), total_jobs, filename
    job_updated = Signal(object)                  # updated Job
    batch_finished = Signal(int, int)             # success_count, fail_count
    worker_error = Signal(str)                    # general error message

    def __init__(
        self,
        db: DatabaseManager,
        workspace_root: str,
        job_ids: Optional[List[int]] = None,
        enable_rotation: bool = False,
        album_id: Optional[int] = None,
        project_id: Optional[int] = None,
        parent=None
    ):
        super().__init__(parent)
        self.db = db
        self.workspace_root = workspace_root
        self.job_ids = job_ids
        self.enable_rotation = enable_rotation
        self.album_id = album_id
        self.project_id = project_id
        self._is_cancelled = False
        self._is_paused = False

    def cancel(self) -> None:
        """Requests cooperative cancellation of remaining jobs."""
        self._is_cancelled = True

    def pause(self) -> None:
        """Requests cooperative pause after the current file finishes."""
        self._is_paused = True

    @property
    def was_paused(self) -> bool:
        return self._is_paused

    @property
    def was_cancelled(self) -> bool:
        return self._is_cancelled

    def run(self) -> None:
        """Executes staging followed by metadata analysis and lossless rotation."""
        jobs_to_process: List[Job] = []
        if self.job_ids:
            for jid in self.job_ids:
                j = self.db.get_job_by_id(jid)
                if j:
                    if self.enable_rotation:
                        if j.status not in (JobStatus.COMPLETED, JobStatus.UPLOADED):
                            jobs_to_process.append(j)
                    else:
                        if j.status not in (JobStatus.ANALYZED, JobStatus.COMPLETED, JobStatus.UPLOADED):
                            jobs_to_process.append(j)
        else:
            if self.project_id is not None:
                all_jobs = self.db.get_jobs_by_project(self.project_id)
            else:
                all_jobs = self.db.get_jobs_by_album(self.album_id)
            if self.enable_rotation:
                jobs_to_process = [
                    j for j in all_jobs
                    if j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZED, JobStatus.FAILED)
                    and j.clip_category != "MARKER"
                ]
            else:
                jobs_to_process = [
                    j for j in all_jobs
                    if j.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.FAILED)
                    and j.clip_category != "MARKER"
                ]

        if not jobs_to_process:
            self.batch_finished.emit(0, 0)
            return

        success_count = 0
        fail_count = 0
        total_jobs = len(jobs_to_process)

        for idx, job in enumerate(jobs_to_process, 1):
            if self._is_cancelled or self._is_paused:
                break
            self.batch_progress.emit(idx, total_jobs, job.original_filename)

            # --- STAGE 1: File Staging (Skipped during direct rotation) ---
            if not self.enable_rotation:
                if not job.staged_path or not os.path.exists(job.staged_path):
                    self.job_started.emit(job.id, "Staging")
                    self.db.update_job_status(job.id, JobStatus.STAGING)
                    job.status = JobStatus.STAGING
                    self.job_updated.emit(job)

                    def _progress_cb(curr: int, tot: int) -> None:
                        self.job_progress.emit(job.id, curr, tot)

                    stage_res: StagingResult = StagingEngine.stage_file(job, self.workspace_root, _progress_cb)

                    if not stage_res.success:
                        self.db.update_job_staging(
                            job.id,
                            status=JobStatus.FAILED,
                            staged_path=None,
                            source_hash=None,
                            staged_hash=None,
                            error_message=stage_res.error_message
                        )
                        job.status = JobStatus.FAILED
                        job.error_message = stage_res.error_message
                        self.job_updated.emit(job)
                        fail_count += 1
                        continue

                    # Staging succeeded
                    self.db.update_job_staging(
                        job.id,
                        status=JobStatus.STAGED,
                        staged_path=stage_res.staged_path,
                        source_hash=stage_res.source_hash,
                        staged_hash=stage_res.staged_hash,
                        error_message=None
                    )
                    job.status = JobStatus.STAGED
                    job.staged_path = stage_res.staged_path
                    job.source_hash = stage_res.source_hash
                    job.staged_hash = stage_res.staged_hash
                    job.error_message = None
                    self.job_updated.emit(job)

            if self._is_cancelled or self._is_paused:
                break

            input_file = job.staged_path if (job.staged_path and os.path.exists(job.staged_path)) else job.source_path

            # --- STAGE 2: Deep Metadata Analysis ---
            if job.status in (JobStatus.READY, JobStatus.PENDING, JobStatus.STAGED, JobStatus.ANALYZING) or not job.metadata_json:
                self.job_started.emit(job.id, "Analyzing")
                self.db.update_job_status(job.id, JobStatus.ANALYZING)
                job.status = JobStatus.ANALYZING
                self.job_updated.emit(job)

                meta: MediaMetadata = MetadataExtractor.extract_metadata(input_file)

                if not meta.is_valid_video:
                    conf_val = meta.rotation_confidence.value if meta.rotation_confidence else None
                    self.db.update_job_metadata(
                        job_id=job.id,
                        status=JobStatus.FAILED,
                        metadata_json=meta.to_json(),
                        resolution=meta.resolution,
                        duration=meta.duration,
                        video_codec=meta.video_codec,
                        audio_codec=meta.audio_codec,
                        existing_rotation=meta.existing_rotation,
                        rotation_source=meta.rotation_source,
                        rotation_confidence=conf_val,
                        rotation_needed=meta.rotation_needed,
                        error_message=meta.error_message or "Invalid video stream"
                    )
                    job.status = JobStatus.FAILED
                    job.error_message = meta.error_message
                    job.rotation_confidence = meta.rotation_confidence
                    self.job_updated.emit(job)
                    fail_count += 1
                    continue

                # Determine final status: flag files with conflicting, unparseable, unsupported, or ambiguous streams
                if (
                    meta.rotation_confidence in (
                        RotationConfidence.CONFLICTING,
                        RotationConfidence.UNPARSEABLE,
                        RotationConfidence.UNSUPPORTED
                    )
                    or meta.is_ambiguous_primary_video
                    or meta.rotation_source in ("conflicting", "invalid", "ambiguous_multiple_video_streams")
                ):
                    final_status = JobStatus.NEEDS_REVIEW
                else:
                    final_status = JobStatus.ANALYZED

                conf_val = meta.rotation_confidence.value if meta.rotation_confidence else None
                self.db.update_job_metadata(
                    job_id=job.id,
                    status=final_status,
                    metadata_json=meta.to_json(),
                    resolution=meta.resolution,
                    duration=meta.duration,
                    video_codec=meta.video_codec,
                    audio_codec=meta.audio_codec,
                    existing_rotation=meta.existing_rotation,
                    rotation_source=meta.rotation_source,
                    rotation_confidence=conf_val,
                    rotation_needed=meta.rotation_needed,
                    error_message=meta.error_message
                )

                job.status = final_status
                job.resolution = meta.resolution
                job.duration = meta.duration
                job.video_codec = meta.video_codec
                job.audio_codec = meta.audio_codec
                job.existing_rotation = meta.existing_rotation
                job.rotation_source = meta.rotation_source
                job.rotation_confidence = meta.rotation_confidence
                job.rotation_needed = meta.rotation_needed
                job.error_message = meta.error_message
                job.metadata_json = meta.to_json()
                self.job_updated.emit(job)
            else:
                meta = MetadataExtractor.extract_metadata(input_file)
                final_status = job.status

            if self._is_cancelled or self._is_paused:
                break

            # --- STAGE 3: Lossless Metadata Rotation ---
            if self.enable_rotation:
                if final_status == JobStatus.NEEDS_REVIEW:
                    # Conservative protection: do not rotate files flagged for manual review
                    success_count += 1
                    continue

                self.job_started.emit(job.id, "Rotating")
                self.db.update_job_status(job.id, JobStatus.PROCESSING)
                job.status = JobStatus.PROCESSING
                self.job_updated.emit(job)

                rot_res: RotationResult = RotationEngine.rotate_video(job, self.workspace_root, meta=meta)

                if rot_res.success:
                    if rot_res.skipped_reason:
                        # Double-rotation prevention: already Rotate Left (90° CCW)
                        self.db.update_job_rotation(
                            job_id=job.id,
                            status=JobStatus.COMPLETED,
                            processed_path=rot_res.processed_path,
                            processed_hash=rot_res.processed_hash,
                            rotation_applied=None,
                            video_stream_hash_before=rot_res.video_stream_hash_before,
                            video_stream_hash_after=rot_res.video_stream_hash_after,
                            audio_stream_hash_before=rot_res.audio_stream_hash_before,
                            audio_stream_hash_after=rot_res.audio_stream_hash_after,
                            error_message=rot_res.skipped_reason
                        )
                        job.status = JobStatus.COMPLETED
                        job.processed_path = rot_res.processed_path
                        job.processed_hash = rot_res.processed_hash
                        job.rotation_applied = None
                        job.error_message = rot_res.skipped_reason
                    else:
                        self.db.update_job_rotation(
                            job_id=job.id,
                            status=JobStatus.COMPLETED,
                            processed_path=rot_res.processed_path,
                            processed_hash=rot_res.processed_hash,
                            rotation_applied=rot_res.rotation_applied,
                            video_stream_hash_before=rot_res.video_stream_hash_before,
                            video_stream_hash_after=rot_res.video_stream_hash_after,
                            audio_stream_hash_before=rot_res.audio_stream_hash_before,
                            audio_stream_hash_after=rot_res.audio_stream_hash_after,
                            error_message=rot_res.warning_message
                        )
                        job.status = JobStatus.COMPLETED
                        job.processed_path = rot_res.processed_path
                        job.processed_hash = rot_res.processed_hash
                        job.rotation_applied = rot_res.rotation_applied
                        job.video_stream_hash_before = rot_res.video_stream_hash_before
                        job.video_stream_hash_after = rot_res.video_stream_hash_after
                        job.audio_stream_hash_before = rot_res.audio_stream_hash_before
                        job.audio_stream_hash_after = rot_res.audio_stream_hash_after
                        job.error_message = rot_res.warning_message

                        # Auto-cleanup intermediate staging file upon successful rotation (Option 1)
                        if (
                            job.staged_path
                            and rot_res.processed_path
                            and os.path.isfile(rot_res.processed_path)
                            and os.path.abspath(job.staged_path) != os.path.abspath(rot_res.processed_path)
                        ):
                            StagingEngine.cleanup_staged_file(job.staged_path, self.workspace_root)

                    self.job_updated.emit(job)
                    success_count += 1
                else:
                    self.db.update_job_rotation(
                        job_id=job.id,
                        status=JobStatus.FAILED,
                        error_message=rot_res.error_message
                    )
                    job.status = JobStatus.FAILED
                    job.error_message = rot_res.error_message
                    self.job_updated.emit(job)
                    fail_count += 1
            else:
                success_count += 1

        self.batch_finished.emit(success_count, fail_count)
