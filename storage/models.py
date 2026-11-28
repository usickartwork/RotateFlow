"""Data models for RotateFlow job tracking, staging, and metadata."""
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional, Dict, Any


class JobStatus(str, Enum):
    PENDING = "PENDING"
    VALIDATING = "VALIDATING"
    READY = "READY"
    STAGING = "STAGING"
    STAGED = "STAGED"
    ANALYZING = "ANALYZING"
    ANALYZED = "ANALYZED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    INVALID = "INVALID"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    UPLOADED = "UPLOADED"


class RotationConfidence(str, Enum):
    """Explicit metadata confidence and extraction state."""
    CONFIRMED_ZERO = "CONFIRMED_ZERO"           # Verified 0° rotation explicitly confirmed
    CONFIRMED_ROTATION = "CONFIRMED_ROTATION"   # Valid rotation metadata detected (e.g. 90, 180, 270)
    MISSING = "MISSING"                         # No rotation metadata found in container or streams
    UNPARSEABLE = "UNPARSEABLE"                 # Metadata exists or malformed but uninterpretable
    CONFLICTING = "CONFLICTING"                 # Disagreement between display matrix and tags
    UNSUPPORTED = "UNSUPPORTED"                 # Non-orthogonal angle (e.g. 45°)


@dataclass
class Job:
    """Represents a video processing job in RotateFlow with staging and metadata tracking."""
    original_filename: str
    source_path: str
    file_size: int
    file_extension: str
    status: JobStatus = JobStatus.PENDING
    id: Optional[int] = None

    # Staging & verification
    staged_path: Optional[str] = None
    source_hash: Optional[str] = None
    staged_hash: Optional[str] = None

    # Deep metadata
    metadata_json: Optional[str] = None
    resolution: Optional[str] = None
    duration: Optional[float] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None

    # Rotation analysis & explicit confidence
    existing_rotation: Optional[int] = None
    rotation_source: Optional[str] = None
    rotation_confidence: Optional[RotationConfidence] = None
    rotation_needed: Optional[bool] = None

    # Lossless processed output & stream verification
    processed_path: Optional[str] = None
    processed_hash: Optional[str] = None
    rotation_applied: Optional[int] = None
    video_stream_hash_before: Optional[str] = None
    video_stream_hash_after: Optional[str] = None
    audio_stream_hash_before: Optional[str] = None
    audio_stream_hash_after: Optional[str] = None

    # Album / Project linkage & smart sorting
    album_id: Optional[int] = None
    project_id: Optional[int] = None
    clip_category: Optional[str] = None  # 'SLOWMO', 'GOAL_MOMENT', 'MARKER'
    edge_energy: Optional[float] = None

    # Error & lifecycle
    error_message: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    @property
    def formatted_size(self) -> str:
        """Returns human-readable file size string."""
        size_bytes = float(self.file_size)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size_bytes < 1024.0 or unit == "TB":
                if unit == "B":
                    return f"{int(size_bytes)} {unit}"
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{self.file_size} B"

    @property
    def formatted_duration(self) -> str:
        """Returns human-readable duration formatted as mm:ss or hh:mm:ss."""
        if self.duration is None or self.duration <= 0:
            return "-"
        total_seconds = int(round(self.duration))
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        if hours > 0:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    @property
    def formatted_rotation(self) -> str:
        """Returns readable rotation description with explicit confidence."""
        if self.rotation_confidence == RotationConfidence.CONFIRMED_ZERO:
            return "0° (Confirmed)"
        elif self.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION:
            return f"{self.existing_rotation}°"
        elif self.rotation_confidence == RotationConfidence.MISSING:
            return "Missing Metadata"
        elif self.rotation_confidence == RotationConfidence.CONFLICTING:
            return "⚠️ Conflicting"
        elif self.rotation_confidence == RotationConfidence.UNPARSEABLE:
            return "⚠️ Unparseable"
        elif self.rotation_confidence == RotationConfidence.UNSUPPORTED:
            return f"⚠️ Unsupported ({self.existing_rotation}°)"
        elif self.status == JobStatus.NEEDS_REVIEW:
            return f"⚠️ {self.rotation_source or 'Needs Review'}"
        elif self.existing_rotation is not None:
            return f"{self.existing_rotation}°"
        return "-"

    @property
    def metadata_dict(self) -> Dict[str, Any]:
        """Parsed dictionary of deep metadata."""
        if not self.metadata_json:
            return {}
        try:
            return json.loads(self.metadata_json)
        except Exception:
            return {}

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Job":
        """Instantiate a Job from a SQLite row dictionary."""
        status_val = row.get("status")
        try:
            status = JobStatus(status_val) if status_val in JobStatus._value2member_map_ else JobStatus.PENDING
        except Exception:
            status = JobStatus.PENDING

        conf_val = row.get("rotation_confidence")
        try:
            conf = RotationConfidence(conf_val) if conf_val in RotationConfidence._value2member_map_ else None
        except Exception:
            conf = None

        return cls(
            id=row.get("id"),
            original_filename=row["original_filename"],
            source_path=row["source_path"],
            file_size=row["file_size"],
            file_extension=row["file_extension"],
            status=status,
            staged_path=row.get("staged_path"),
            source_hash=row.get("source_hash"),
            staged_hash=row.get("staged_hash"),
            metadata_json=row.get("metadata_json"),
            resolution=row.get("resolution"),
            duration=row.get("duration"),
            video_codec=row.get("video_codec"),
            audio_codec=row.get("audio_codec"),
            existing_rotation=row.get("existing_rotation"),
            rotation_source=row.get("rotation_source"),
            rotation_confidence=conf,
            rotation_needed=bool(row.get("rotation_needed")) if row.get("rotation_needed") is not None else None,
            processed_path=row.get("processed_path"),
            processed_hash=row.get("processed_hash"),
            rotation_applied=row.get("rotation_applied"),
            video_stream_hash_before=row.get("video_stream_hash_before"),
            video_stream_hash_after=row.get("video_stream_hash_after"),
            audio_stream_hash_before=row.get("audio_stream_hash_before"),
            audio_stream_hash_after=row.get("audio_stream_hash_after"),
            album_id=row.get("album_id"),
            project_id=row.get("project_id"),
            clip_category=row.get("clip_category"),
            edge_energy=row.get("edge_energy"),
            error_message=row.get("error_message"),
            created_at=row.get("created_at", datetime.utcnow().isoformat()),
            updated_at=row.get("updated_at", datetime.utcnow().isoformat()),
        )


class UploadStatus(str, Enum):
    """Lifecycle status for a Google Photos upload operation."""
    READY = "READY"
    UPLOADING = "UPLOADING"
    PAUSED = "PAUSED"
    UPLOADED_BYTES = "UPLOADED_BYTES"
    CREATING_MEDIA_ITEM = "CREATING_MEDIA_ITEM"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class UploadRecord:
    """Represents a Google Photos upload transaction for a rotated video."""
    job_id: int
    output_path: str
    original_filename: str
    file_size: int
    file_hash: str
    status: UploadStatus = UploadStatus.READY
    id: Optional[int] = None
    uploaded_bytes: int = 0
    total_bytes: int = 0
    resumable_session_url: Optional[str] = None
    upload_token: Optional[str] = None
    media_item_id: Optional[str] = None
    product_url: Optional[str] = None
    album_id: Optional[str] = None
    retry_count: int = 0
    error_message: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    @property
    def formatted_size(self) -> str:
        """Returns human-readable file size string."""
        size_bytes = float(self.file_size)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size_bytes < 1024.0 or unit == "TB":
                if unit == "B":
                    return f"{int(size_bytes)} {unit}"
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{self.file_size} B"

    @property
    def progress_percentage(self) -> float:
        """Returns upload progress percentage."""
        if not self.total_bytes or self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.uploaded_bytes / self.total_bytes) * 100.0)

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "UploadRecord":
        """Instantiate an UploadRecord from a SQLite row dictionary."""
        status_val = row.get("status")
        try:
            status = UploadStatus(status_val) if status_val in UploadStatus._value2member_map_ else UploadStatus.READY
        except Exception:
            status = UploadStatus.READY

        return cls(
            id=row.get("id"),
            job_id=row["job_id"],
            output_path=row["output_path"],
            original_filename=row["original_filename"],
            file_size=row["file_size"],
            file_hash=row["file_hash"],
            status=status,
            uploaded_bytes=row.get("uploaded_bytes", 0),
            total_bytes=row.get("total_bytes", row["file_size"]),
            resumable_session_url=row.get("resumable_session_url"),
            upload_token=row.get("upload_token"),
            media_item_id=row.get("media_item_id"),
            product_url=row.get("product_url"),
            album_id=row.get("album_id"),
            retry_count=row.get("retry_count", 0),
            error_message=row.get("error_message"),
            created_at=row.get("created_at", datetime.utcnow().isoformat()),
            updated_at=row.get("updated_at", datetime.utcnow().isoformat()),
        )


@dataclass
class AlbumRecord:
    """Represents a Google Photos album created by RotateFlow."""
    google_album_id: str
    title: str
    id: Optional[int] = None
    product_url: Optional[str] = None
    shareable_url: Optional[str] = None
    is_writeable: bool = True
    media_items_count: int = 0
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    @property
    def is_local_only(self) -> bool:
        """Returns True if this project/album has not yet been created on Google Photos."""
        return not self.google_album_id or self.google_album_id.startswith("local:")

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "AlbumRecord":
        """Instantiate an AlbumRecord from a SQLite row dictionary."""
        return cls(
            id=row.get("id"),
            google_album_id=row["google_album_id"],
            title=row["title"],
            product_url=row.get("product_url"),
            shareable_url=row.get("shareable_url"),
            is_writeable=bool(row.get("is_writeable", 1)),
            media_items_count=row.get("media_items_count", 0),
            created_at=row.get("created_at", datetime.utcnow().isoformat()),
            updated_at=row.get("updated_at", datetime.utcnow().isoformat()),
        )


@dataclass
class EventProject:
    """Represents a dual-album mini-soccer event project (Video Slowmo + Goal Moment)."""
    venue_name: str
    team_name: str
    slowmo_album_id: int
    goal_album_id: int
    id: Optional[int] = None
    external_match_id: Optional[str] = None
    website_team_slug: Optional[str] = None
    website_team_name: Optional[str] = None
    website_venue_name: Optional[str] = None
    website_match_date: Optional[str] = None
    website_image_url: Optional[str] = None
    website_team_url: Optional[str] = None
    website_pending_sync: bool = False
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    @property
    def display_title(self) -> str:
        if self.team_name:
            return f"{self.venue_name} - {self.team_name}"
        return self.venue_name

    @classmethod
    def format_album_titles(cls, venue_name: str, team_name: str) -> tuple:
        """Return canonical (slowmo_title, goal_title) for an event."""
        venue = venue_name.strip()
        team = team_name.strip()
        suffix = f"{venue} - {team}" if team else venue
        return f"Video Slowmo {suffix}", f"Goal Moment {suffix}"

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "EventProject":
        return cls(
            id=row.get("id"),
            venue_name=row["venue_name"],
            team_name=row["team_name"],
            slowmo_album_id=row["slowmo_album_id"],
            goal_album_id=row["goal_album_id"],
            external_match_id=row.get("external_match_id"),
            website_team_slug=row.get("website_team_slug"),
            website_team_name=row.get("website_team_name"),
            website_venue_name=row.get("website_venue_name"),
            website_match_date=row.get("website_match_date"),
            website_image_url=row.get("website_image_url"),
            website_team_url=row.get("website_team_url"),
            website_pending_sync=bool(row.get("website_pending_sync", 0)),
            created_at=row.get("created_at", datetime.utcnow().isoformat()),
            updated_at=row.get("updated_at", datetime.utcnow().isoformat()),
        )


@dataclass
class ArenaRecord:
    """Saved mini soccer arena preset with name, city, and cover photo URL or local path."""
    name: str
    image_url: Optional[str] = None
    city: Optional[str] = None
    id: Optional[int] = None
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    @property
    def slug(self) -> str:
        """Generate URL-safe slug from name."""
        import re
        s = self.name.lower().strip()
        s = re.sub(r"[^\w\s-]", "", s)
        return re.sub(r"[-\s]+", "-", s).strip("-") or f"arena-{self.id or 'item'}"

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "ArenaRecord":
        return cls(
            id=row.get("id"),
            name=row["name"],
            image_url=row.get("image_url"),
            city=row.get("city"),
            created_at=row.get("created_at", datetime.utcnow().isoformat()),
            updated_at=row.get("updated_at", datetime.utcnow().isoformat()),
        )


