"""RotateFlow core business logic, validation, settings, staging, and metadata."""
from .file_validator import FileValidator, ValidationResult
from .settings import SettingsManager, AppSettings, WorkspaceStatus
from .staging_engine import StagingEngine, StagingResult, PreflightResult
from .metadata_extractor import MetadataExtractor, MediaMetadata
from .rotation_engine import RotationEngine, RotationResult, ProcessingCleanupReport
from .token_storage import TokenStorage, KeychainError
from .auth_manager import GoogleAuthManager, AuthResult, AuthError
from .upload_engine import (
    GooglePhotosUploadClient,
    PreUploadValidator,
    UploadError,
    UploadCancelledError,
    RateLimitExceededError,
    MediaItemCreationError,
    AlbumError,
    AlbumCreationError,
    AlbumListError,
    AlbumPermissionError,
    validate_google_photos_url,
)
from .upload_worker import UploadWorker

__all__ = [
    "FileValidator",
    "ValidationResult",
    "SettingsManager",
    "AppSettings",
    "WorkspaceStatus",
    "StagingEngine",
    "StagingResult",
    "PreflightResult",
    "MetadataExtractor",
    "MediaMetadata",
    "RotationEngine",
    "RotationResult",
    "ProcessingCleanupReport",
    "TokenStorage",
    "KeychainError",
    "GoogleAuthManager",
    "AuthResult",
    "AuthError",
    "GooglePhotosUploadClient",
    "PreUploadValidator",
    "UploadError",
    "UploadCancelledError",
    "RateLimitExceededError",
    "MediaItemCreationError",
    "AlbumError",
    "AlbumCreationError",
    "AlbumListError",
    "AlbumPermissionError",
    "validate_google_photos_url",
    "UploadWorker",
]
