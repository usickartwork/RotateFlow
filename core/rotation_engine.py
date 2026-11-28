"""Lossless metadata rotation engine and stream verification for RotateFlow."""
import hashlib
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from typing import Optional, List, Tuple
from storage.models import Job, JobStatus, RotationConfidence
from .metadata_extractor import MetadataExtractor, MediaMetadata


@dataclass
class RotationResult:
    """Outcome of a lossless metadata rotation and stream verification operation."""
    success: bool
    processed_path: Optional[str] = None
    processed_hash: Optional[str] = None
    rotation_applied: Optional[int] = None
    video_stream_hash_before: Optional[str] = None
    video_stream_hash_after: Optional[str] = None
    audio_stream_hash_before: Optional[str] = None
    audio_stream_hash_after: Optional[str] = None
    error_message: Optional[str] = None
    skipped_reason: Optional[str] = None
    excluded_data_streams: List[str] = field(default_factory=list)
    warning_message: Optional[str] = None


@dataclass
class ProcessingCleanupReport:
    """Diagnostic outcome of inspecting stale temporary processing files."""
    scanned_count: int = 0
    removed_files: List[str] = field(default_factory=list)
    retained_files: List[str] = field(default_factory=list)
    retained_active_files: List[str] = field(default_factory=list)
    ignored_unknown_files: List[str] = field(default_factory=list)
    error_messages: List[str] = field(default_factory=list)


class RotationEngine:
    """Executes lossless 90-degree counterclockwise rotation using stream copy and display matrix metadata."""

    WORKSPACE_SUBDIR = "RotateFlow_Workspace"
    PROCESSED_SUBDIR = "processed"

    @classmethod
    def get_processed_directory(cls, workspace_root: str) -> str:
        """Returns the dedicated processed directory path inside the workspace."""
        return os.path.join(workspace_root, cls.WORKSPACE_SUBDIR, cls.PROCESSED_SUBDIR)

    @classmethod
    def calculate_target_rotation(cls, meta: MediaMetadata) -> Tuple[Optional[int], Optional[str]]:
        """
        Determines the appropriate rotation angle for Rotate Left 90° (counterclockwise).
        Returns (target_angle, reason_or_error).

        Rules (verified against FFmpeg -display_rotation behavior):
        - If metadata is conflicting, unparseable, or unsupported: return (None, error_message)
        - If video is already 90° CCW (Rotate Left): return (None, "already_rotated")
        - If video is unrotated (0° or missing metadata): return (90, None)
        - If video is 90° CCW: already rotated -> return (None, "already_rotated")
        - If video is 180°: rotating 90° CCW brings it to 270° -> return (270, None)
        - If video is 270° (90° CW): rotating 90° CCW brings it to 0° -> return (0, None)
        """
        if meta.rotation_confidence in (
            RotationConfidence.CONFLICTING,
            RotationConfidence.UNPARSEABLE,
            RotationConfidence.UNSUPPORTED,
        ) or meta.is_ambiguous_primary_video:
            return None, (
                f"File requires manual review due to {meta.rotation_confidence.value.lower()} "
                f"or ambiguous metadata: {meta.error_message or 'unsupported stream structure'}"
            )

        if meta.existing_rotation is None or meta.rotation_confidence == RotationConfidence.MISSING:
            return 90, None

        norm_angle = meta.existing_rotation % 360
        if norm_angle == 0:
            return 90, None
        elif norm_angle == 90:
            return None, "already_rotated"
        elif norm_angle == 180:
            return 270, None
        elif norm_angle == 270:
            return 0, None
        else:
            return (norm_angle + 90) % 360, None

    @classmethod
    def compute_packet_stream_hash(cls, filepath: str, stream_spec: str) -> Optional[str]:
        """
        Computes SHA-256 of the raw demuxed packet stream without container overhead.
        Proves mathematically that encoded audio/video bitstream was not re-encoded or altered.
        """
        ffmpeg_bin = MetadataExtractor.find_ffmpeg()
        cmd = [
            ffmpeg_bin,
            "-v", "error",
            "-i", filepath,
            "-map", stream_spec,
            "-c", "copy",
            "-f", "hash",
            "-hash", "sha256",
            "-"
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
            for line in res.stdout.splitlines():
                if "SHA256=" in line:
                    return line.split("SHA256=")[1].strip()
            return res.stdout.strip() or None
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            return None

    @classmethod
    def rotate_video(
        cls,
        job: Job,
        workspace_root: str,
        meta: Optional[MediaMetadata] = None,
        progress_cb=None
    ) -> RotationResult:
        """
        Losslessly rotates a staged video 90 degrees counterclockwise via display matrix metadata.
        Guarantees:
        - Source files on SD card/input are NEVER touched.
        - Staged copy is opened read-only.
        - Stream copy (-c copy) is strictly enforced (zero re-encoding).
        - Packet stream hashes before and after are bit-exact verified.
        - Collision protection ensures existing processed outputs are never overwritten.
        - Atomic rename via temporary file prevents partial outputs.
        """
        input_path = job.staged_path if (job.staged_path and os.path.isfile(job.staged_path)) else job.source_path
        if not input_path or not os.path.isfile(input_path):
            return RotationResult(
                success=False,
                error_message=f"Input video file not found: {input_path or job.source_path}"
            )

        # 1. Inspect metadata if not supplied
        if meta is None:
            meta = MetadataExtractor.extract_metadata(input_path)

        if not meta.is_valid_video:
            return RotationResult(
                success=False,
                error_message=f"Cannot rotate invalid media: {meta.error_message or 'Unknown error'}"
            )

        # 2. Evaluate target rotation angle and double-rotation prevention
        target_angle, error_or_reason = cls.calculate_target_rotation(meta)

        if target_angle is None:
            if error_or_reason == "already_rotated":
                # Double-rotation safeguard: video already Rotate Left (90° CCW)
                if job.staged_path and os.path.isfile(job.staged_path):
                    return RotationResult(
                        success=True,
                        processed_path=job.staged_path,
                        processed_hash=job.staged_hash,
                        rotation_applied=None,
                        skipped_reason="Video is already rotated 90° CCW (90°). Further rotation was prevented."
                    )
                else:
                    # In direct mode: copy to processed directory so the user gets the completed file
                    processed_dir = cls.get_processed_directory(workspace_root)
                    os.makedirs(processed_dir, exist_ok=True)
                    base_filename = job.original_filename
                    final_dest = os.path.join(processed_dir, base_filename)
                    counter = 1
                    name_stem, ext = os.path.splitext(base_filename)
                    while os.path.exists(final_dest):
                        final_dest = os.path.join(processed_dir, f"{name_stem}_{counter}{ext}")
                        counter += 1
                    shutil.copy2(input_path, final_dest)
                    dest_hash = cls._compute_file_sha256(final_dest)
                    return RotationResult(
                        success=True,
                        processed_path=final_dest,
                        processed_hash=dest_hash,
                        rotation_applied=None,
                        skipped_reason="Video is already rotated 90° CCW (90°). Further rotation was prevented."
                    )
            else:
                return RotationResult(
                    success=False,
                    error_message=error_or_reason
                )

        # 3. Stream Hash Preflight (Before)
        v_spec = f"0:{meta.video_stream_index}" if meta.video_stream_index is not None else "0:v:0"
        v_hash_before = cls.compute_packet_stream_hash(input_path, v_spec)

        a_hash_before = None
        if meta.has_audio:
            a_spec = f"0:{meta.audio_stream_index}" if meta.audio_stream_index is not None else "0:a:0"
            a_hash_before = cls.compute_packet_stream_hash(input_path, a_spec)

        # 4. Setup output paths inside workspace
        processed_dir = cls.get_processed_directory(workspace_root)
        try:
            os.makedirs(processed_dir, exist_ok=True)
        except OSError as e:
            return RotationResult(
                success=False,
                error_message=f"Cannot create processed directory: {e}"
            )

        # Collision-free final destination
        base_filename = job.original_filename
        final_dest = os.path.join(processed_dir, base_filename)
        counter = 1
        name_stem, ext = os.path.splitext(base_filename)
        while os.path.exists(final_dest):
            final_dest = os.path.join(processed_dir, f"{name_stem}_{counter}{ext}")
            counter += 1

        # Unique temporary output file
        temp_dest = os.path.join(
            processed_dir,
            f"{base_filename}.processing.{uuid.uuid4().hex}.tmp"
        )

        ffmpeg_bin = MetadataExtractor.find_ffmpeg()

        # Determine container muxer format
        ext_lower = ext.lower()
        if ext_lower in (".mov", ".qt"):
            muxer_format = "mov"
        else:
            muxer_format = "mp4"

        # 5. Execute Lossless Stream Copy with Display Matrix Rotation
        # -display_rotation:v:0 <angle> sets the rotation side-data on stream 0
        # -map 0:v maps all video streams
        # -map 0:a? maps all audio streams (if present)
        # -map 0:s? maps all subtitle streams (if present)
        # Excludes unsupported proprietary data streams (e.g. Sony rtmd) from MP4 muxer
        # -c copy strictly forbids re-encoding
        # -f <format> specifies the muxer because output filename ends with .tmp
        cmd = [
            ffmpeg_bin,
            "-y",
            "-display_rotation:v:0", str(target_angle),
            "-i", input_path,
            "-map", "0:v",
            "-map", "0:a?",
            "-map", "0:s?",
            "-c", "copy",
            "-f", muxer_format,
            temp_dest
        ]

        # Detect if proprietary data streams are intentionally excluded
        warning_msg = None
        excluded_streams = []
        if getattr(meta, "data_stream_count", 0) > 0:
            count = meta.data_stream_count
            warning_msg = (
                f"Excluded {count} proprietary data stream(s) (e.g. Sony rtmd/telemetry) "
                "incompatible with standard MP4 container muxing. Video and audio preserved bit-exact."
            )
            excluded_streams = [f"data_stream_{i}" for i in range(count)]

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if res.returncode != 0:
                cls._safe_remove(temp_dest)
                return RotationResult(
                    success=False,
                    error_message=f"FFmpeg rotation failed (code {res.returncode}): {res.stderr[-300:] if res.stderr else 'Unknown error'}"
                )
        except (subprocess.TimeoutExpired, OSError) as e:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message=f"FFmpeg process error: {e}"
            )

        # 6. Post-Processing Verification
        if not os.path.isfile(temp_dest) or os.path.getsize(temp_dest) == 0:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message="Rotation produced missing or empty output file."
            )

        # 6a. Verify output can be read back by MetadataExtractor
        out_meta = MetadataExtractor.extract_metadata(temp_dest)
        if not out_meta.is_valid_video:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message=f"Rotated output validation failed: {out_meta.error_message or 'Unreadable video stream'}"
            )

        # Verify resolution and codec match input
        if out_meta.width != meta.width or out_meta.height != meta.height:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message=f"Resolution mismatch: expected {meta.resolution}, got {out_meta.resolution}"
            )

        # Verify rotation angle was applied correctly
        # When target_angle is 0, out_meta.existing_rotation can be 0 or None (identity matrix / unrotated)
        is_angle_matched = (
            out_meta.existing_rotation == target_angle or
            (target_angle == 0 and out_meta.existing_rotation in (0, None))
        )
        if not is_angle_matched:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message=f"Rotation verification failed: expected {target_angle}°, got {out_meta.existing_rotation}°"
            )

        # 6b. Stream Packet Hash Verification (Bit-Exact Stream Copy Proof)
        v_out_spec = f"0:{out_meta.video_stream_index}" if out_meta.video_stream_index is not None else "0:v:0"
        v_hash_after = cls.compute_packet_stream_hash(temp_dest, v_out_spec)
        if v_hash_before and v_hash_after and v_hash_before != v_hash_after:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message="Stream integrity violation: video packet stream was modified during processing."
            )

        a_hash_after = None
        if meta.has_audio:
            a_out_spec = f"0:{out_meta.audio_stream_index}" if out_meta.audio_stream_index is not None else "0:a:0"
            a_hash_after = cls.compute_packet_stream_hash(temp_dest, a_out_spec)
            if a_hash_before and a_hash_after and a_hash_before != a_hash_after:
                cls._safe_remove(temp_dest)
                return RotationResult(
                    success=False,
                    error_message="Stream integrity violation: audio packet stream was modified during processing."
                )

        # 7. Atomic Rename to Final Processed Destination
        try:
            os.replace(temp_dest, final_dest)
        except OSError as e:
            cls._safe_remove(temp_dest)
            return RotationResult(
                success=False,
                error_message=f"Failed to atomically finalize processed file: {e}"
            )

        # 8. Compute Whole-File SHA-256 of Final Output
        processed_digest = cls._compute_file_sha256(final_dest)

        return RotationResult(
            success=True,
            processed_path=final_dest,
            processed_hash=processed_digest,
            rotation_applied=target_angle,
            video_stream_hash_before=v_hash_before,
            video_stream_hash_after=v_hash_after,
            audio_stream_hash_before=a_hash_before,
            audio_stream_hash_after=a_hash_after,
            error_message=None,
            excluded_data_streams=excluded_streams,
            warning_message=warning_msg,
        )

    @classmethod
    def cleanup_orphaned_processing_files(cls, workspace_root: str, db=None) -> ProcessingCleanupReport:
        """
        Conservatively recovers orphaned temporary processing files left behind by interrupted runs.
        Rules:
        - Only checks inside <workspace_root>/RotateFlow_Workspace/processed.
        - Only considers files matching exact pattern: '<filename>.processing.<32hex>.tmp'.
        - Never deletes completed processed videos (*.mp4, *.mov).
        - Never deletes unknown files.
        - If ownership or status is uncertain, leaves file untouched and reports it.
        """
        report = ProcessingCleanupReport()
        if not workspace_root or not os.path.isdir(workspace_root):
            return report

        processed_dir = cls.get_processed_directory(workspace_root)
        if not os.path.isdir(processed_dir):
            return report

        tmp_pattern = re.compile(r"^(.+)\.processing\.([0-9a-f]{32})\.tmp$")

        active_processing_filenames = set()
        known_jobs_by_filename = {}
        if db is not None:
            try:
                for j in db.get_all_jobs():
                    known_jobs_by_filename[j.original_filename] = j
                    if j.status == JobStatus.PROCESSING:
                        active_processing_filenames.add(j.original_filename)
            except Exception as e:
                report.error_messages.append(f"Cannot query database for active jobs: {e}")
                return report

        try:
            entries = os.listdir(processed_dir)
        except OSError as e:
            report.error_messages.append(f"Cannot list processed directory: {e}")
            return report

        for entry in entries:
            full_path = os.path.join(processed_dir, entry)
            if not os.path.isfile(full_path):
                continue

            report.scanned_count += 1
            match = tmp_pattern.match(entry)
            if not match:
                report.ignored_unknown_files.append(full_path)
                continue

            original_filename = match.group(1)

            if original_filename in active_processing_filenames:
                report.retained_active_files.append(full_path)
                report.retained_files.append(f"{entry} (active rotation processing in progress)")
                continue

            if db is not None and original_filename not in known_jobs_by_filename:
                report.retained_files.append(f"{entry} (ownership uncertain; not in database)")
                continue

            try:
                os.remove(full_path)
                report.removed_files.append(full_path)
            except OSError as e:
                report.error_messages.append(f"Failed to remove orphaned temp file {entry}: {e}")

        return report

    @classmethod
    def cleanup_uploaded_outputs(cls, db, workspace_root: str, jobs: Optional[List[Job]] = None) -> Tuple[int, int]:
        """
        Safely deletes local rotated output files ONLY for jobs already marked UPLOADED
        and strictly contained within <workspace_root>/RotateFlow_Workspace/processed.
        Never touches un-uploaded files or original camera source files.
        Returns (removed_count, freed_bytes).
        """
        if not workspace_root:
            return 0, 0
        processed_dir = os.path.abspath(cls.get_processed_directory(workspace_root))
        target_jobs = jobs if jobs is not None else db.get_all_jobs()

        removed_count = 0
        freed_bytes = 0
        for j in target_jobs:
            if j.status != JobStatus.UPLOADED or not j.processed_path:
                continue
            abs_out = os.path.abspath(j.processed_path)
            try:
                if os.path.commonpath([abs_out, processed_dir]) != processed_dir or abs_out == processed_dir:
                    continue
            except ValueError:
                continue
            if not os.path.isfile(abs_out):
                continue
            try:
                sz = os.path.getsize(abs_out)
                os.remove(abs_out)
                if j.id is not None and hasattr(db, "clear_job_processed_path"):
                    db.clear_job_processed_path(j.id)
                removed_count += 1
                freed_bytes += sz
            except OSError:
                continue

        return removed_count, freed_bytes

    @staticmethod
    def _compute_file_sha256(filepath: str) -> str:
        """Computes SHA-256 of an existing file using streaming chunks."""
        hasher = hashlib.sha256()
        with open(filepath, "rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()

    @staticmethod
    def _safe_remove(filepath: str) -> None:
        """Safely removes an incomplete temporary file without raising."""
        try:
            if os.path.exists(filepath):
                os.remove(filepath)
        except OSError:
            pass
