"""Atomic, verified streaming staging engine for RotateFlow."""
import hashlib
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple, Dict, Any, Callable
from storage.models import Job, JobStatus


CHUNK_SIZE = 1024 * 1024  # 1 MB streaming chunk


@dataclass
class StagingResult:
    """Result of a single file staging operation."""
    success: bool
    staged_path: Optional[str] = None
    source_hash: Optional[str] = None
    staged_hash: Optional[str] = None
    error_message: Optional[str] = None


@dataclass
class CleanupReport:
    """Diagnostic outcome of inspecting stale temporary staging files."""
    scanned_count: int = 0
    removed_files: List[str] = field(default_factory=list)
    retained_files: List[str] = field(default_factory=list)
    retained_active_files: List[str] = field(default_factory=list)
    ignored_unknown_files: List[str] = field(default_factory=list)
    error_messages: List[str] = field(default_factory=list)


@dataclass
class PreflightResult:
    """Storage preflight check outcome."""
    is_sufficient: bool
    total_required_bytes: int
    available_bytes: int
    error_message: Optional[str] = None

    @property
    def formatted_required(self) -> str:
        size = float(self.total_required_bytes)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size < 1024.0 or unit == "TB":
                return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{self.total_required_bytes} B"

    @property
    def formatted_available(self) -> str:
        size = float(self.available_bytes)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size < 1024.0 or unit == "TB":
                return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{self.available_bytes} B"


class StagingEngine:
    """Manages verified copy of source files from SD cards / Finder into external workspace."""

    STAGING_SUBDIR = "staging"

    @classmethod
    def get_staging_directory(cls, workspace_root: str) -> str:
        """Return dedicated staging directory on the external drive."""
        return os.path.join(workspace_root, "RotateFlow_Workspace", cls.STAGING_SUBDIR)

    @classmethod
    def check_preflight(cls, jobs: List[Job], workspace_root: Optional[str]) -> PreflightResult:
        """
        Calculates total staging payload and verifies destination capacity.
        Requires a 20% safety margin.
        """
        if not workspace_root or not os.path.isdir(workspace_root):
            return PreflightResult(
                is_sufficient=False,
                total_required_bytes=0,
                available_bytes=0,
                error_message="External storage workspace is not configured or volume is unmounted."
            )

        total_source_bytes = sum(j.file_size for j in jobs if j.file_size > 0)
        # Add 20% margin for staging overhead
        required_bytes = int(total_source_bytes * 1.2)

        try:
            usage = shutil.disk_usage(workspace_root)
            available = usage.free
        except OSError as e:
            return PreflightResult(
                is_sufficient=False,
                total_required_bytes=required_bytes,
                available_bytes=0,
                error_message=f"Failed to query external storage capacity: {e}"
            )

        if available < required_bytes:
            return PreflightResult(
                is_sufficient=False,
                total_required_bytes=required_bytes,
                available_bytes=available,
                error_message=(
                    f"Insufficient space on external storage. Required: {required_bytes / (1024**3):.2f} GB "
                    f"(with safety margin), Available: {available / (1024**3):.2f} GB."
                )
            )

        return PreflightResult(
            is_sufficient=True,
            total_required_bytes=required_bytes,
            available_bytes=available,
            error_message=None
        )

    @classmethod
    def stage_file(
        cls,
        job: Job,
        workspace_root: str,
        progress_cb: Optional[Callable[[int, int], None]] = None
    ) -> StagingResult:
        """
        Performs an atomic, streaming, verified copy of a source video into the external workspace.
        Never alters or touches original source video.
        """
        # 1. Source existence and permission check
        src_path = os.path.normpath(job.source_path)
        if not os.path.isfile(src_path):
            return StagingResult(
                success=False,
                error_message=f"Source file does not exist: {src_path}"
            )

        try:
            initial_stat = os.stat(src_path)
        except OSError as e:
            return StagingResult(
                success=False,
                error_message=f"Cannot stat source file (device may be unmounted): {e}"
            )

        # 2. Setup staging folder
        staging_dir = cls.get_staging_directory(workspace_root)
        try:
            os.makedirs(staging_dir, exist_ok=True)
        except OSError as e:
            return StagingResult(
                success=False,
                error_message=f"Cannot create staging directory on external volume: {e}"
            )

        # 3. Determine safe destination path
        target_filename = job.original_filename
        final_dest = os.path.join(staging_dir, target_filename)

        # Protection against overwriting existing files
        if os.path.exists(final_dest):
            # Check if this destination is an identical already-staged file
            dest_size = os.path.getsize(final_dest)
            if dest_size == initial_stat.st_size:
                # Quick verification if already staged
                dest_hash = cls._compute_file_sha256(final_dest)
                src_hash = cls._compute_file_sha256(src_path)
                if dest_hash == src_hash:
                    return StagingResult(
                        success=True,
                        staged_path=final_dest,
                        source_hash=src_hash,
                        staged_hash=dest_hash,
                        error_message=None
                    )
            # Otherwise generate collision-free unique filename
            stem, ext = os.path.splitext(target_filename)
            unique_filename = f"{stem}_{uuid.uuid4().hex[:8]}{ext}"
            final_dest = os.path.join(staging_dir, unique_filename)

        # 4. Stream write into temporary file on same filesystem
        temp_dest = f"{final_dest}.staging.{uuid.uuid4().hex}.tmp"
        src_hasher = hashlib.sha256()
        bytes_copied = 0

        try:
            with open(src_path, "rb") as f_src, open(temp_dest, "wb") as f_dst:
                while True:
                    chunk = f_src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    src_hasher.update(chunk)
                    f_dst.write(chunk)
                    bytes_copied += len(chunk)
                    if progress_cb:
                        progress_cb(bytes_copied, initial_stat.st_size)
                    # Defense against concurrent growth of source file
                    if bytes_copied > initial_stat.st_size:
                        cls._safe_remove(temp_dest)
                        return StagingResult(
                            success=False,
                            error_message="Source file was modified or grew during copying."
                        )

                # Flush and fsync to external drive hardware
                f_dst.flush()
                try:
                    os.fsync(f_dst.fileno())
                except OSError:
                    pass  # Some network or non-POSIX drives may not support fsync

            # 5. Verify staged file size
            temp_size = os.path.getsize(temp_dest)
            if temp_size != initial_stat.st_size:
                cls._safe_remove(temp_dest)
                return StagingResult(
                    success=False,
                    error_message=f"Staged file size mismatch: expected {initial_stat.st_size}, got {temp_size}"
                )

            # 6. Verify staged SHA-256 hash
            source_digest = src_hasher.hexdigest()
            staged_digest = cls._compute_file_sha256(temp_dest)
            if source_digest != staged_digest:
                cls._safe_remove(temp_dest)
                return StagingResult(
                    success=False,
                    error_message=f"Integrity check failed: staged SHA-256 ({staged_digest[:8]}...) != source ({source_digest[:8]}...)"
                )

            # 7. Re-check source integrity to confirm source was NOT modified during read
            final_src_stat = os.stat(src_path)
            if final_src_stat.st_size != initial_stat.st_size or final_src_stat.st_mtime != initial_stat.st_mtime:
                cls._safe_remove(temp_dest)
                return StagingResult(
                    success=False,
                    error_message="Source file was modified or corrupted while copying."
                )

            # 8. Atomic rename into final staging destination
            os.replace(temp_dest, final_dest)

            return StagingResult(
                success=True,
                staged_path=final_dest,
                source_hash=source_digest,
                staged_hash=staged_digest,
                error_message=None
            )

        except (OSError, PermissionError) as e:
            cls._safe_remove(temp_dest)
            return StagingResult(
                success=False,
                error_message=f"Staging failed due to I/O error or drive disconnect: {e}"
            )
        except Exception as e:
            cls._safe_remove(temp_dest)
            return StagingResult(
                success=False,
                error_message=f"Unexpected error during staging: {e}"
            )

    @classmethod
    def cleanup_orphaned_staging_files(cls, workspace_root: str, db=None) -> CleanupReport:
        """
        Conservatively recovers orphaned temporary staging files left behind by interrupted runs.
        Rules:
        - Only checks inside <workspace_root>/RotateFlow_Workspace/staging. Never scans entire drive.
        - Only considers files matching exact pattern: '<filename>.staging.<32hex>.tmp'.
        - Never deletes completed staged videos (*.mp4, *.mov).
        - Never deletes unknown files.
        - Never deletes a temp file if an active staging operation is running.
        - If ownership or status is uncertain, leaves file untouched and reports it.
        """
        report = CleanupReport()
        if not workspace_root or not os.path.isdir(workspace_root):
            return report

        staging_dir = cls.get_staging_directory(workspace_root)
        if not os.path.isdir(staging_dir):
            return report

        tmp_pattern = re.compile(r"^(.+)\.staging\.([0-9a-f]{32})\.tmp$")

        known_jobs_by_filename = {}
        active_staging_filenames = set()
        if db is not None:
            try:
                all_jobs = db.get_all_jobs()
                for j in all_jobs:
                    known_jobs_by_filename[j.original_filename] = j
                    if j.status == JobStatus.STAGING:
                        active_staging_filenames.add(j.original_filename)
            except Exception as e:
                report.error_messages.append(f"Cannot query database for active jobs: {e}")
                return report

        try:
            entries = os.listdir(staging_dir)
        except OSError as e:
            report.error_messages.append(f"Cannot list staging directory: {e}")
            return report

        for entry in entries:
            full_path = os.path.join(staging_dir, entry)
            if not os.path.isfile(full_path):
                continue

            report.scanned_count += 1
            match = tmp_pattern.match(entry)
            if not match:
                # Regular staged video or unknown file: NEVER touch
                report.ignored_unknown_files.append(full_path)
                continue

            original_filename = match.group(1)

            # Never delete if currently associated with an active staging operation
            if original_filename in active_staging_filenames:
                report.retained_active_files.append(full_path)
                report.retained_files.append(f"{entry} (active staging operation in progress)")
                continue

            # Verify ownership via database
            if db is not None and original_filename not in known_jobs_by_filename:
                # Ownership is uncertain
                report.retained_files.append(f"{entry} (ownership uncertain; not in database)")
                continue

            # Confirmed orphaned temporary file
            try:
                os.remove(full_path)
                report.removed_files.append(full_path)
            except OSError as e:
                report.error_messages.append(f"Failed to remove orphaned temp file {entry}: {e}")

        return report

    @classmethod
    def cleanup_staged_file(cls, staged_path: Optional[str], workspace_root: str) -> bool:
        """
        Safely removes an intermediate staged video from the workspace staging directory.
        Strict safety:
        - Resolves absolute paths.
        - Verifies staged_path is strictly inside <workspace_root>/RotateFlow_Workspace/staging.
        - Never touches or deletes files outside of the staging folder (such as source or processed files).
        - Returns True if the file was safely removed, False otherwise.
        """
        if not staged_path or not workspace_root:
            return False

        try:
            staging_dir = os.path.abspath(cls.get_staging_directory(workspace_root))
            abs_staged = os.path.abspath(staged_path)

            # Must reside within staging_dir and not be staging_dir itself
            rel = os.path.relpath(abs_staged, staging_dir)
            if rel.startswith("..") or rel == "." or os.path.isabs(rel):
                return False

            if not os.path.isfile(abs_staged):
                return False

            os.remove(abs_staged)
            return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def _compute_file_sha256(filepath: str) -> str:
        """Computes SHA-256 of an existing file using streaming chunks."""
        hasher = hashlib.sha256()
        with open(filepath, "rb") as f:
            while chunk := f.read(CHUNK_SIZE):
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
