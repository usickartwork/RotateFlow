"""Persistent SQLite database manager for RotateFlow jobs and uploads with migrations."""
import sqlite3
import os
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Dict, Any
from .models import Job, JobStatus, UploadRecord, UploadStatus, AlbumRecord, EventProject, ArenaRecord


class DatabaseManager:
    """Thread-safe SQLite manager for persistent job and upload tracking."""

    # Schema column definitions for automatic additive migration on jobs table
    COLUMNS_SCHEMA: Dict[str, str] = {
        "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
        "original_filename": "TEXT NOT NULL",
        "source_path": "TEXT NOT NULL",
        "file_size": "INTEGER NOT NULL",
        "file_extension": "TEXT NOT NULL",
        "status": "TEXT NOT NULL DEFAULT 'PENDING'",
        "staged_path": "TEXT",
        "source_hash": "TEXT",
        "staged_hash": "TEXT",
        "metadata_json": "TEXT",
        "resolution": "TEXT",
        "duration": "REAL",
        "video_codec": "TEXT",
        "audio_codec": "TEXT",
        "existing_rotation": "INTEGER",
        "rotation_source": "TEXT",
        "rotation_confidence": "TEXT",
        "rotation_needed": "INTEGER",
        "processed_path": "TEXT",
        "processed_hash": "TEXT",
        "rotation_applied": "INTEGER",
        "video_stream_hash_before": "TEXT",
        "video_stream_hash_after": "TEXT",
        "audio_stream_hash_before": "TEXT",
        "audio_stream_hash_after": "TEXT",
        "album_id": "INTEGER",
        "project_id": "INTEGER",
        "clip_category": "TEXT",
        "edge_energy": "REAL",
        "error_message": "TEXT",
        "created_at": "TEXT NOT NULL",
        "updated_at": "TEXT NOT NULL",
    }

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            base_dir = os.path.expanduser("~/.rotateflow")
            os.makedirs(base_dir, exist_ok=True)
            self.db_path = os.path.join(base_dir, "rotateflow.db")
        else:
            self.db_path = db_path
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)

        self._initialize_schema()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _initialize_schema(self) -> None:
        """Create tables, indexes, and apply additive column migrations safely."""
        with self._get_connection() as conn:
            # 1. Base jobs table creation
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    original_filename TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    file_extension TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)

            # 2. Additive column migration for jobs
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(jobs);")
            existing_cols = {row["name"] for row in cursor.fetchall()}

            for col_name, col_def in self.COLUMNS_SCHEMA.items():
                if col_name not in existing_cols:
                    cursor.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def.split('PRIMARY KEY')[0]};")

            # 2b. Migration: remove legacy global UNIQUE constraint on jobs.source_path
            # so reused SD card paths (e.g. C0001.MP4) can be imported into new events/albums
            has_unique_source = False
            cursor.execute("PRAGMA index_list(jobs);")
            for idx in cursor.fetchall():
                if idx["unique"]:
                    idx_name = idx["name"]
                    cursor.execute(f"PRAGMA index_info('{idx_name}');")
                    cols = [c["name"] for c in cursor.fetchall()]
                    if cols == ["source_path"]:
                        has_unique_source = True
                        break

            if has_unique_source:
                conn.commit()
                conn.execute("PRAGMA foreign_keys=OFF;")
                col_defs = ",\n                    ".join(
                    f"{col_name} {col_def}" for col_name, col_def in self.COLUMNS_SCHEMA.items()
                )
                col_names = ", ".join(self.COLUMNS_SCHEMA.keys())
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(f"CREATE TABLE jobs_migrated (\n                    {col_defs}\n                );")
                conn.execute(f"INSERT INTO jobs_migrated ({col_names}) SELECT {col_names} FROM jobs;")
                conn.execute("DROP TABLE jobs;")
                conn.execute("ALTER TABLE jobs_migrated RENAME TO jobs;")
                conn.commit()
                conn.execute("PRAGMA foreign_keys=ON;")

            # 3. Indexes for jobs
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_source_path ON jobs(source_path);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_album_id ON jobs(album_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_project_id ON jobs(project_id);")

            # 4. Uploads table for Google Photos Phase 4B.2 & 4B.3
            conn.execute("""
                CREATE TABLE IF NOT EXISTS uploads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL,
                    output_path TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    file_hash TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'READY',
                    uploaded_bytes INTEGER NOT NULL DEFAULT 0,
                    total_bytes INTEGER NOT NULL DEFAULT 0,
                    resumable_session_url TEXT,
                    upload_token TEXT,
                    media_item_id TEXT,
                    product_url TEXT,
                    album_id TEXT,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_uploads_job_id ON uploads(job_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_uploads_status ON uploads(status);")

            # Check if album_id exists in uploads table (migration for existing DBs)
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(uploads);")
            existing_upload_cols = [c[1] for c in cursor.fetchall()]
            if "album_id" not in existing_upload_cols:
                conn.execute("ALTER TABLE uploads ADD COLUMN album_id TEXT;")

            # 5. Albums table for Google Photos Phase 4B.3 & 4B.3.1
            conn.execute("""
                CREATE TABLE IF NOT EXISTS albums (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    google_album_id TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    product_url TEXT,
                    shareable_url TEXT,
                    is_writeable INTEGER NOT NULL DEFAULT 1,
                    media_items_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_albums_google_id ON albums(google_album_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_albums_title ON albums(title);")

            # Check if shareable_url exists in albums table (additive migration)
            cursor.execute("PRAGMA table_info(albums);")
            existing_album_cols = [c[1] for c in cursor.fetchall()]
            if "shareable_url" not in existing_album_cols:
                conn.execute("ALTER TABLE albums ADD COLUMN shareable_url TEXT;")

            # 6. Dual-Album Event Projects table (Slowmo + Goal Moment)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS event_projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    venue_name TEXT NOT NULL,
                    team_name TEXT NOT NULL,
                    slowmo_album_id INTEGER NOT NULL,
                    goal_album_id INTEGER NOT NULL,
                    external_match_id TEXT,
                    website_team_slug TEXT,
                    website_team_name TEXT,
                    website_venue_name TEXT,
                    website_match_date TEXT,
                    website_image_url TEXT,
                    website_team_url TEXT,
                    website_pending_sync INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)

            cursor.execute("PRAGMA table_info(event_projects);")
            existing_proj_cols = {row["name"] for row in cursor.fetchall()}
            proj_migrations = {
                "external_match_id": "TEXT",
                "website_team_slug": "TEXT",
                "website_team_name": "TEXT",
                "website_venue_name": "TEXT",
                "website_match_date": "TEXT",
                "website_image_url": "TEXT",
                "website_team_url": "TEXT",
                "website_pending_sync": "INTEGER NOT NULL DEFAULT 0",
            }
            for col_name, col_def in proj_migrations.items():
                if col_name not in existing_proj_cols:
                    conn.execute(f"ALTER TABLE event_projects ADD COLUMN {col_name} {col_def};")

            # 7. Saved Mini Soccer Arenas table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS arenas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    image_url TEXT,
                    city TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)

            cursor.execute("PRAGMA table_info(arenas);")
            existing_arena_cols = {row["name"] for row in cursor.fetchall()}
            if "city" not in existing_arena_cols:
                conn.execute("ALTER TABLE arenas ADD COLUMN city TEXT;")

            conn.commit()

    def insert_job(self, job: Job) -> Job:
        """Insert a new job record."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO jobs (
                    original_filename, source_path, file_size, file_extension, status,
                    staged_path, source_hash, staged_hash, metadata_json,
                    resolution, duration, video_codec, audio_codec,
                    existing_rotation, rotation_source, rotation_confidence, rotation_needed,
                    processed_path, processed_hash, rotation_applied,
                    video_stream_hash_before, video_stream_hash_after,
                    audio_stream_hash_before, audio_stream_hash_after,
                    album_id, project_id, clip_category, edge_energy,
                    error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (
                job.original_filename,
                job.source_path,
                job.file_size,
                job.file_extension,
                job.status.value,
                job.staged_path,
                job.source_hash,
                job.staged_hash,
                job.metadata_json,
                job.resolution,
                job.duration,
                job.video_codec,
                job.audio_codec,
                job.existing_rotation,
                job.rotation_source,
                job.rotation_confidence.value if job.rotation_confidence else None,
                1 if job.rotation_needed else (0 if job.rotation_needed is False else None),
                job.processed_path,
                job.processed_hash,
                job.rotation_applied,
                job.video_stream_hash_before,
                job.video_stream_hash_after,
                job.audio_stream_hash_before,
                job.audio_stream_hash_after,
                job.album_id,
                job.project_id,
                job.clip_category,
                job.edge_energy,
                job.error_message,
                now,
                now
            ))
            conn.commit()
            job.id = cursor.lastrowid
            job.created_at = now
            job.updated_at = now
            return job

    def exists_by_source_path(self, source_path: str) -> bool:
        """Check if a source path is already tracked."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM jobs WHERE source_path = ? LIMIT 1;", (source_path,))
            return cursor.fetchone() is not None

    def get_all_jobs(self) -> List[Job]:
        """Fetch all jobs ordered by id ascending."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs ORDER BY id ASC;")
            rows = cursor.fetchall()
            return [Job.from_row(dict(r)) for r in rows]

    def get_jobs_by_album(self, album_id: Optional[int]) -> List[Job]:
        """Fetch jobs belonging to a specific album/project ID (or all jobs if album_id is None)."""
        if album_id is None:
            return self.get_all_jobs()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE album_id = ? ORDER BY id ASC;", (album_id,))
            rows = cursor.fetchall()
            return [Job.from_row(dict(r)) for r in rows]

    def clear_jobs_by_album(self, album_id: int) -> int:
        """Delete jobs belonging to a specific album/project upon explicit user action."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM jobs WHERE album_id = ?;", (album_id,))
            conn.commit()
            return cursor.rowcount

    def get_job_by_id(self, job_id: int) -> Optional[Job]:
        """Fetch a single job by id."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,))
            row = cursor.fetchone()
            if row:
                return Job.from_row(dict(row))
            return None

    def get_job_by_source_path(self, source_path: str) -> Optional[Job]:
        """Fetch the most recent job matching source_path."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE source_path = ? ORDER BY id DESC LIMIT 1;", (source_path,))
            row = cursor.fetchone()
            if row:
                return Job.from_row(dict(row))
            return None

    def update_job_status(self, job_id: int, status: JobStatus, error_message: Optional[str] = None) -> bool:
        """Update job status and optional error message atomically."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs SET status = ?, error_message = ?, updated_at = ?
                WHERE id = ?;
            """, (status.value, error_message, now, job_id))
            conn.commit()
            return cursor.rowcount > 0

    def update_job_staging(
        self,
        job_id: int,
        status: JobStatus,
        staged_path: Optional[str],
        source_hash: Optional[str],
        staged_hash: Optional[str],
        error_message: Optional[str] = None
    ) -> bool:
        """Update staging paths, hashes, and status."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs SET
                    status = ?,
                    staged_path = ?,
                    source_hash = ?,
                    staged_hash = ?,
                    error_message = ?,
                    updated_at = ?
                WHERE id = ?;
            """, (status.value, staged_path, source_hash, staged_hash, error_message, now, job_id))
            conn.commit()
            return cursor.rowcount > 0

    def update_job_metadata(
        self,
        job_id: int,
        status: JobStatus,
        metadata_json: str,
        resolution: Optional[str],
        duration: Optional[float],
        video_codec: Optional[str],
        audio_codec: Optional[str],
        existing_rotation: Optional[int],
        rotation_source: Optional[str],
        rotation_confidence: Optional[str],
        rotation_needed: Optional[bool],
        error_message: Optional[str] = None
    ) -> bool:
        """Update extracted deep metadata, rotation intent, and confidence."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs SET
                    status = ?,
                    metadata_json = ?,
                    resolution = ?,
                    duration = ?,
                    video_codec = ?,
                    audio_codec = ?,
                    existing_rotation = ?,
                    rotation_source = ?,
                    rotation_confidence = ?,
                    rotation_needed = ?,
                    error_message = ?,
                    updated_at = ?
                WHERE id = ?;
            """, (
                status.value,
                metadata_json,
                resolution,
                duration,
                video_codec,
                audio_codec,
                existing_rotation,
                rotation_source,
                rotation_confidence,
                1 if rotation_needed else (0 if rotation_needed is False else None),
                error_message,
                now,
                job_id
            ))
            conn.commit()
            return cursor.rowcount > 0

    def update_job_rotation(
        self,
        job_id: int,
        status: JobStatus,
        processed_path: Optional[str] = None,
        processed_hash: Optional[str] = None,
        rotation_applied: Optional[int] = None,
        video_stream_hash_before: Optional[str] = None,
        video_stream_hash_after: Optional[str] = None,
        audio_stream_hash_before: Optional[str] = None,
        audio_stream_hash_after: Optional[str] = None,
        error_message: Optional[str] = None
    ) -> bool:
        """Update processed output path, hashes, and stream verification hashes."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs SET
                    status = ?,
                    processed_path = ?,
                    processed_hash = ?,
                    rotation_applied = ?,
                    video_stream_hash_before = ?,
                    video_stream_hash_after = ?,
                    audio_stream_hash_before = ?,
                    audio_stream_hash_after = ?,
                    error_message = ?,
                    updated_at = ?
                WHERE id = ?;
            """, (
                status.value,
                processed_path,
                processed_hash,
                rotation_applied,
                video_stream_hash_before,
                video_stream_hash_after,
                audio_stream_hash_before,
                audio_stream_hash_after,
                error_message,
                now,
                job_id
            ))
            conn.commit()
            return cursor.rowcount > 0

    def recover_interrupted_jobs(self) -> int:
        """
        Recover jobs interrupted during active transitions.
        Also recovers in-flight uploads.
        """
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()

            # If crashed during staging, reset to PENDING
            cursor.execute("""
                UPDATE jobs SET status = 'PENDING', error_message = 'Staging interrupted by app restart', updated_at = ?
                WHERE status = 'STAGING';
            """, (now,))
            staging_recovered = cursor.rowcount

            # If crashed during analysis, reset to STAGED
            cursor.execute("""
                UPDATE jobs SET status = 'STAGED', error_message = 'Analysis interrupted by app restart', updated_at = ?
                WHERE status = 'ANALYZING';
            """, (now,))
            analyzing_recovered = cursor.rowcount

            # If crashed during rotation processing, reset to ANALYZED
            cursor.execute("""
                UPDATE jobs SET status = 'ANALYZED', error_message = 'Rotation processing interrupted by app restart', updated_at = ?
                WHERE status = 'PROCESSING';
            """, (now,))
            processing_recovered = cursor.rowcount

            conn.commit()

        # Also recover any interrupted upload records
        self.recover_interrupted_uploads()

        return staging_recovered + analyzing_recovered + processing_recovered

    def delete_job(self, job_id: int) -> bool:
        """Delete a single job by id upon explicit user action."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM uploads WHERE job_id = ?;", (job_id,))
            cursor.execute("DELETE FROM jobs WHERE id = ?;", (job_id,))
            conn.commit()
            return cursor.rowcount > 0

    def delete_jobs(self, job_ids: List[int]) -> int:
        """Delete multiple jobs by id upon explicit user action."""
        if not job_ids:
            return 0
        with self._get_connection() as conn:
            cursor = conn.cursor()
            placeholders = ",".join("?" for _ in job_ids)
            cursor.execute(f"DELETE FROM uploads WHERE job_id IN ({placeholders});", job_ids)
            cursor.execute(f"DELETE FROM jobs WHERE id IN ({placeholders});", job_ids)
            conn.commit()
            return cursor.rowcount

    def update_job_processed_hash(self, job_id: int, new_hash: str) -> bool:
        """Update the processed_hash recorded for a job."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs
                SET processed_hash = ?, updated_at = ?
                WHERE id = ?;
            """, (new_hash, now, job_id))
            conn.commit()
            return cursor.rowcount > 0

    def reset_job_for_retry(self, job_id: int) -> bool:
        """Reset a failed job and clear its upload record so it can be cleanly retried."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs
                SET status = 'READY', error_message = NULL, updated_at = ?
                WHERE id = ?;
            """, (now, job_id))
            cursor.execute("DELETE FROM uploads WHERE job_id = ?;", (job_id,))
            conn.commit()
            return cursor.rowcount > 0

    def clear_all_jobs(self) -> int:
        """Delete all jobs upon explicit user action."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM jobs;")
            conn.commit()
            return cursor.rowcount

    # =========================================================================
    # Uploads Management (Google Photos Phase 4B.2)
    # =========================================================================

    def create_upload_record(self, record: UploadRecord) -> UploadRecord:
        """Insert a new upload record for a job."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO uploads (
                    job_id, output_path, original_filename, file_size, file_hash,
                    status, uploaded_bytes, total_bytes, resumable_session_url,
                    upload_token, media_item_id, product_url, album_id, retry_count,
                    error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (
                record.job_id,
                record.output_path,
                record.original_filename,
                record.file_size,
                record.file_hash,
                record.status.value,
                record.uploaded_bytes,
                record.total_bytes or record.file_size,
                record.resumable_session_url,
                record.upload_token,
                record.media_item_id,
                record.product_url,
                record.album_id,
                record.retry_count,
                record.error_message,
                now,
                now
            ))
            conn.commit()
            record.id = cursor.lastrowid
            record.created_at = now
            record.updated_at = now
            return record

    def get_upload_by_id(self, upload_id: int) -> Optional[UploadRecord]:
        """Fetch single upload record by id."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM uploads WHERE id = ?;", (upload_id,))
            row = cursor.fetchone()
            return UploadRecord.from_row(dict(row)) if row else None

    def get_upload_by_job_id(self, job_id: int) -> Optional[UploadRecord]:
        """Fetch most recent upload record by job_id."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM uploads WHERE job_id = ? ORDER BY id DESC LIMIT 1;", (job_id,))
            row = cursor.fetchone()
            return UploadRecord.from_row(dict(row)) if row else None

    def get_all_uploads(self) -> List[UploadRecord]:
        """Fetch all upload records ordered by id ascending."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM uploads ORDER BY id ASC;")
            rows = cursor.fetchall()
            return [UploadRecord.from_row(dict(r)) for r in rows]

    def update_upload_progress(
        self,
        upload_id: int,
        uploaded_bytes: int,
        total_bytes: int,
        status: UploadStatus = UploadStatus.UPLOADING
    ) -> None:
        """Update transmitted bytes progress and status."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE uploads
                SET uploaded_bytes = ?, total_bytes = ?, status = ?, updated_at = ?
                WHERE id = ?;
            """, (uploaded_bytes, total_bytes, status.value, now, upload_id))
            conn.commit()

    def update_upload_session(self, upload_id: int, session_url: str) -> None:
        """Record the active resumable session URL."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE uploads
                SET resumable_session_url = ?, status = 'UPLOADING', updated_at = ?
                WHERE id = ?;
            """, (session_url, now, upload_id))
            conn.commit()

    def update_upload_token(self, upload_id: int, upload_token: str) -> None:
        """Record the returned upload token and mark bytes uploaded."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE uploads
                SET upload_token = ?, status = 'UPLOADED_BYTES', updated_at = ?
                WHERE id = ?;
            """, (upload_token, now, upload_id))
            conn.commit()

    def update_upload_completed(
        self,
        upload_id: int,
        media_item_id: str,
        product_url: Optional[str] = None,
        album_id: Optional[str] = None,
    ) -> None:
        """Mark upload and Google Photos media item creation completed."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE uploads
                SET status = 'COMPLETED',
                    media_item_id = ?,
                    product_url = ?,
                    album_id = COALESCE(?, album_id),
                    error_message = NULL,
                    updated_at = ?
                WHERE id = ?;
            """, (media_item_id, product_url, album_id, now, upload_id))
            # Also update linked job status to UPLOADED
            cursor.execute("SELECT job_id FROM uploads WHERE id = ?;", (upload_id,))
            row = cursor.fetchone()
            if row:
                cursor.execute("UPDATE jobs SET status = 'UPLOADED', updated_at = ? WHERE id = ?;", (now, row["job_id"]))
            conn.commit()

    def update_upload_failed(self, upload_id: int, error_message: str) -> None:
        """Mark upload attempt failed with user-safe error message."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE uploads
                SET status = 'FAILED', error_message = ?, updated_at = ?
                WHERE id = ?;
            """, (error_message, now, upload_id))
            conn.commit()

    def update_upload_cancelled(self, upload_id: int) -> None:
        """Mark upload cancelled by user."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE uploads
                SET status = 'CANCELLED', error_message = 'Upload cancelled by user', updated_at = ?
                WHERE id = ?;
            """, (now, upload_id))
            conn.commit()

    def update_upload_paused(self, upload_id: int, uploaded_bytes: int, total_bytes: int) -> None:
        """Mark upload paused by user while preserving session URL and progress offset."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE uploads
                SET uploaded_bytes = ?, total_bytes = ?, status = 'PAUSED', error_message = NULL, updated_at = ?
                WHERE id = ?;
            """, (uploaded_bytes, total_bytes, now, upload_id))
            conn.commit()

    def recover_interrupted_uploads(self) -> int:
        """Safely recover in-flight uploads after abrupt app termination."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE uploads
                SET status = 'FAILED',
                    error_message = 'Upload interrupted by application restart',
                    updated_at = ?
                WHERE status IN ('UPLOADING', 'CREATING_MEDIA_ITEM');
            """, (now,))
            conn.commit()
            return cursor.rowcount

    # =========================================================================
    # Albums Management (Google Photos Phase 4B.3)
    # =========================================================================

    def create_or_update_album(self, album: AlbumRecord) -> AlbumRecord:
        """Insert or update a Google Photos album created by RotateFlow."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO albums (
                    google_album_id, title, product_url, shareable_url, is_writeable, media_items_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(google_album_id) DO UPDATE SET
                    title = excluded.title,
                    product_url = COALESCE(excluded.product_url, albums.product_url),
                    shareable_url = COALESCE(excluded.shareable_url, albums.shareable_url),
                    is_writeable = excluded.is_writeable,
                    media_items_count = excluded.media_items_count,
                    updated_at = excluded.updated_at;
            """, (
                album.google_album_id,
                album.title,
                album.product_url,
                album.shareable_url,
                1 if album.is_writeable else 0,
                album.media_items_count,
                album.created_at or now,
                now,
            ))
            conn.commit()
            # Retrieve generated/existing row ID
            cursor.execute("SELECT id, created_at, updated_at, shareable_url, product_url FROM albums WHERE google_album_id = ?;", (album.google_album_id,))
            row = cursor.fetchone()
            if row:
                album.id = row["id"]
                album.created_at = row["created_at"]
                album.updated_at = row["updated_at"]
                album.shareable_url = row["shareable_url"]
                album.product_url = row["product_url"]
            return album

    def update_album_shareable_url(self, album_db_id: int, shareable_url: str) -> bool:
        """Update shareable_url for an album by its database ID."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE albums
                SET shareable_url = ?, updated_at = ?
                WHERE id = ?;
            """, (shareable_url, now, album_db_id))
            conn.commit()
            return cursor.rowcount > 0

    def update_album_shareable_url_by_google_id(self, google_album_id: str, shareable_url: str) -> bool:
        """Update shareable_url for an album by its Google Photos album ID."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE albums
                SET shareable_url = ?, updated_at = ?
                WHERE google_album_id = ?;
            """, (shareable_url, now, google_album_id))
            conn.commit()
            return cursor.rowcount > 0

    def get_album_by_id(self, album_db_id: int) -> Optional[AlbumRecord]:
        """Fetch single album by local database primary key id."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM albums WHERE id = ?;", (album_db_id,))
            row = cursor.fetchone()
            return AlbumRecord.from_row(dict(row)) if row else None

    def get_album_by_google_id(self, google_album_id: str) -> Optional[AlbumRecord]:
        """Fetch single album by Google Photos album ID."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM albums WHERE google_album_id = ?;", (google_album_id,))
            row = cursor.fetchone()
            return AlbumRecord.from_row(dict(row)) if row else None

    def get_album_by_title(self, title: str) -> Optional[AlbumRecord]:
        """Fetch single album by exact title."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM albums WHERE title = ? ORDER BY id DESC LIMIT 1;", (title,))
            row = cursor.fetchone()
            return AlbumRecord.from_row(dict(row)) if row else None

    def get_all_albums(self) -> List[AlbumRecord]:
        """Fetch all albums created via RotateFlow, ordered by title ascending."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM albums ORDER BY title ASC, id DESC;")
            rows = cursor.fetchall()
            return [AlbumRecord.from_row(dict(r)) for r in rows]

    def delete_album(self, google_album_id: str) -> bool:
        """Delete local album record."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM albums WHERE google_album_id = ?;", (google_album_id,))
            conn.commit()
            return cursor.rowcount > 0

    def delete_album_by_id(self, album_db_id: int) -> bool:
        """Delete local album record and its queued jobs metadata (never deletes disk files)."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM jobs WHERE album_id = ?;", (album_db_id,))
            cursor.execute("DELETE FROM albums WHERE id = ?;", (album_db_id,))
            conn.commit()
            return cursor.rowcount > 0

    def promote_local_album(
        self,
        album_db_id: int,
        google_album_id: str,
        product_url: Optional[str] = None,
        shareable_url: Optional[str] = None,
        is_writeable: bool = True,
    ) -> Optional[AlbumRecord]:
        """Update a local-only project album with real Google Photos album details."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE albums
                SET google_album_id = ?,
                    product_url = ?,
                    shareable_url = ?,
                    is_writeable = ?,
                    updated_at = ?
                WHERE id = ?;
            """, (google_album_id, product_url, shareable_url, 1 if is_writeable else 0, now, album_db_id))
            conn.commit()
        return self.get_album_by_id(album_db_id)

    def get_album_job_stats(self) -> Dict[int, Dict[str, int]]:
        """Return per-album counts of total, completed, and uploaded video jobs."""
        stats: Dict[int, Dict[str, int]] = {}
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT
                    album_id,
                    COUNT(*) AS total,
                    SUM(CASE WHEN status IN ('COMPLETED', 'UPLOADED') THEN 1 ELSE 0 END) AS rotated,
                    SUM(CASE WHEN status = 'UPLOADED' THEN 1 ELSE 0 END) AS uploaded
                FROM jobs
                WHERE album_id IS NOT NULL
                GROUP BY album_id;
            """)
            for row in cursor.fetchall():
                stats[row["album_id"]] = {
                    "total": row["total"] or 0,
                    "rotated": row["rotated"] or 0,
                    "uploaded": row["uploaded"] or 0,
                }
        return stats



    def create_event_project(self, project: EventProject) -> EventProject:
        """Persist a new dual-album EventProject."""
        import uuid as _uuid
        now = datetime.utcnow().isoformat()
        ext_id = project.external_match_id or f"rf-{_uuid.uuid4().hex}"
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO event_projects (
                    venue_name, team_name, slowmo_album_id, goal_album_id, external_match_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """, (
                project.venue_name,
                project.team_name,
                project.slowmo_album_id,
                project.goal_album_id,
                ext_id,
                now,
                now,
            ))
            conn.commit()
            project.id = cursor.lastrowid
            project.external_match_id = ext_id
            project.created_at = now
            project.updated_at = now
            return project

    def update_event_website_config(
        self,
        project_id: int,
        team_slug: str,
        team_name: str,
        venue_name: str,
        match_date: str,
        image_url: Optional[str] = None,
        pending_sync: bool = True,
    ) -> Optional[EventProject]:
        """Persist Mini Soccer Docs target info and guarantee a stable external_match_id for idempotent retries."""
        import uuid as _uuid
        proj = self.get_event_project_by_id(project_id)
        if not proj:
            return None
        ext_id = proj.external_match_id or f"rf-{project_id}-{_uuid.uuid4().hex[:12]}"
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE event_projects
                SET external_match_id = ?,
                    website_team_slug = ?,
                    website_team_name = ?,
                    website_venue_name = ?,
                    website_match_date = ?,
                    website_image_url = ?,
                    website_pending_sync = ?,
                    updated_at = ?
                WHERE id = ?;
            """, (
                ext_id,
                team_slug,
                team_name,
                venue_name,
                match_date,
                image_url,
                1 if pending_sync else 0,
                now,
                project_id,
            ))
            conn.commit()
        return self.get_event_project_by_id(project_id)

    def mark_event_website_synced(self, project_id: int, team_url: Optional[str]) -> Optional[EventProject]:
        """Record successful Mini Soccer Docs ingestion and clear pending_sync flag."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE event_projects
                SET website_team_url = ?,
                    website_pending_sync = 0,
                    updated_at = ?
                WHERE id = ?;
            """, (team_url, now, project_id))
            conn.commit()
        return self.get_event_project_by_id(project_id)

    def get_all_event_projects(self) -> List[EventProject]:
        """Fetch all dual-album EventProjects ordered newest first."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM event_projects ORDER BY id DESC;")
            return [EventProject.from_row(dict(r)) for r in cursor.fetchall()]

    def get_event_project_by_id(self, project_id: int) -> Optional[EventProject]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM event_projects WHERE id = ?;", (project_id,))
            row = cursor.fetchone()
            return EventProject.from_row(dict(row)) if row else None

    def delete_event_project(self, project_id: int) -> bool:
        """Delete an EventProject, its queued jobs metadata, and its paired album records (never touches disk)."""
        proj = self.get_event_project_by_id(project_id)
        if not proj:
            return False
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM jobs WHERE project_id = ?;", (project_id,))
            cursor.execute("DELETE FROM event_projects WHERE id = ?;", (project_id,))
            cursor.execute("DELETE FROM albums WHERE id IN (?, ?);", (proj.slowmo_album_id, proj.goal_album_id))
            conn.commit()
            return cursor.rowcount > 0

    def get_jobs_by_project(self, project_id: int) -> List[Job]:
        """Fetch all jobs belonging to an EventProject."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE project_id = ? ORDER BY id ASC;", (project_id,))
            return [Job.from_row(dict(r)) for r in cursor.fetchall()]

    def clear_jobs_by_project(self, project_id: int) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM jobs WHERE project_id = ?;", (project_id,))
            conn.commit()
            return cursor.rowcount

    def update_job_classification(
        self,
        job_id: int,
        clip_category: Optional[str],
        album_id: Optional[int],
        edge_energy: Optional[float] = None,
        duration: Optional[float] = None,
    ) -> bool:
        """Update smart-sort classification and target album linkage for a job."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE jobs
                SET clip_category = ?,
                    album_id = ?,
                    edge_energy = COALESCE(?, edge_energy),
                    duration = COALESCE(?, duration),
                    updated_at = ?
                WHERE id = ?;
            """, (clip_category, album_id, edge_energy, duration, now, job_id))
            conn.commit()
            return cursor.rowcount > 0

    def clear_job_processed_path(self, job_id: int) -> bool:
        """Clear processed_path after verified post-upload local output cleanup."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE jobs SET processed_path = NULL, updated_at = ? WHERE id = ?;",
                (now, job_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    def get_event_project_job_stats(self) -> Dict[int, Dict[str, int]]:
        """Return per-project counts of total, slowmo, goal, marker, rotated, and uploaded jobs."""
        stats: Dict[int, Dict[str, int]] = {}
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT
                    project_id,
                    COUNT(*) AS total,
                    SUM(CASE WHEN clip_category = 'SLOWMO' THEN 1 ELSE 0 END) AS slowmo,
                    SUM(CASE WHEN clip_category = 'GOAL_MOMENT' THEN 1 ELSE 0 END) AS goal,
                    SUM(CASE WHEN clip_category = 'MARKER' THEN 1 ELSE 0 END) AS marker,
                    SUM(CASE WHEN status IN ('COMPLETED', 'UPLOADED') THEN 1 ELSE 0 END) AS rotated,
                    SUM(CASE WHEN status = 'UPLOADED' THEN 1 ELSE 0 END) AS uploaded
                FROM jobs
                WHERE project_id IS NOT NULL
                GROUP BY project_id;
            """)
            for row in cursor.fetchall():
                stats[row["project_id"]] = {
                    "total": row["total"] or 0,
                    "slowmo": row["slowmo"] or 0,
                    "goal": row["goal"] or 0,
                    "marker": row["marker"] or 0,
                    "rotated": row["rotated"] or 0,
                    "uploaded": row["uploaded"] or 0,
                }
        return stats

    # =========================================================================
    # Mini Soccer Arena Presets (Phase 5)
    # =========================================================================

    def save_arena(
        self,
        name: str,
        image_url: Optional[str] = None,
        city: Optional[str] = None,
        arena_id: Optional[int] = None,
    ) -> ArenaRecord:
        """Create or update a saved Mini Soccer Arena preset."""
        now = datetime.utcnow().isoformat()
        name_clean = name.strip()
        img_clean = image_url.strip() if image_url and image_url.strip() else None
        city_clean = city.strip() if city and city.strip() else None

        with self._get_connection() as conn:
            cursor = conn.cursor()
            if arena_id is not None:
                cursor.execute("""
                    UPDATE arenas
                    SET name = ?,
                        image_url = ?,
                        city = ?,
                        updated_at = ?
                    WHERE id = ?;
                """, (name_clean, img_clean, city_clean, now, arena_id))
            else:
                cursor.execute("""
                    INSERT INTO arenas (name, image_url, city, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        image_url = excluded.image_url,
                        city = excluded.city,
                        updated_at = excluded.updated_at;
                """, (name_clean, img_clean, city_clean, now, now))
                arena_id = cursor.lastrowid

            conn.commit()

        # Fetch the created/updated record
        if arena_id:
            record = self.get_arena_by_id(arena_id)
            if record:
                return record
        return self.get_arena_by_name(name_clean)  # fallback

    def get_all_arenas(self) -> List[ArenaRecord]:
        """Fetch all saved arenas ordered alphabetically by name."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM arenas ORDER BY name ASC;")
            return [ArenaRecord.from_row(dict(r)) for r in cursor.fetchall()]

    def get_arena_by_id(self, arena_id: int) -> Optional[ArenaRecord]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM arenas WHERE id = ?;", (arena_id,))
            row = cursor.fetchone()
            return ArenaRecord.from_row(dict(row)) if row else None

    def get_arena_by_name(self, name: str) -> Optional[ArenaRecord]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM arenas WHERE LOWER(name) = LOWER(?);", (name.strip(),))
            row = cursor.fetchone()
            return ArenaRecord.from_row(dict(row)) if row else None

    def delete_arena(self, arena_id: int) -> bool:
        """Delete an arena preset from local database."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM arenas WHERE id = ?;", (arena_id,))
            conn.commit()
            return cursor.rowcount > 0



