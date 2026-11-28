"""Settings and workspace configuration management for RotateFlow."""
import json
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Optional, Tuple, Dict, Any


@dataclass
class AppSettings:
    """Application user settings."""
    workspace_directory: Optional[str] = None
    theme_preference: str = "system"  # 'system', 'dark', 'light'
    default_rotation_strategy: str = "metadata_only"  # strictly metadata-only
    automatic_file_deletion: bool = False  # permanently disabled
    google_photos_client_id: Optional[str] = None  # OAuth 2.0 Desktop Client ID


@dataclass
class WorkspaceStatus:
    """Detailed health check of the designated external workspace."""
    is_available: bool
    is_writable: bool
    free_bytes: int = 0
    total_bytes: int = 0
    error_message: Optional[str] = None

    @property
    def formatted_free(self) -> str:
        """Human-readable free space."""
        size_bytes = float(self.free_bytes)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size_bytes < 1024.0 or unit == "TB":
                if unit == "B":
                    return f"{int(size_bytes)} {unit}"
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{self.free_bytes} B"

    @property
    def formatted_total(self) -> str:
        """Human-readable total capacity."""
        size_bytes = float(self.total_bytes)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size_bytes < 1024.0 or unit == "TB":
                if unit == "B":
                    return f"{int(size_bytes)} {unit}"
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{self.total_bytes} B"


class SettingsManager:
    """Loads, validates, and persists user settings atomically."""

    def __init__(self, config_file_path: Optional[str] = None):
        if config_file_path is None:
            config_dir = os.path.expanduser("~/.rotateflow")
            os.makedirs(config_dir, exist_ok=True)
            self.config_path = os.path.join(config_dir, "settings.json")
        else:
            self.config_path = config_file_path
            os.makedirs(os.path.dirname(os.path.abspath(self.config_path)), exist_ok=True)

        self.settings: AppSettings = self._load_settings()

    def _load_settings(self) -> AppSettings:
        if not os.path.isfile(self.config_path):
            return AppSettings()
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return AppSettings(
                    workspace_directory=data.get("workspace_directory"),
                    theme_preference=data.get("theme_preference", "system"),
                    default_rotation_strategy="metadata_only",
                    automatic_file_deletion=False,  # non-negotiable rule
                    google_photos_client_id=data.get("google_photos_client_id")
                )
        except Exception:
            return AppSettings()

    def save_settings(self) -> bool:
        """Persist settings atomically using a temporary file."""
        data = asdict(self.settings)
        # Always enforce non-negotiable defaults
        data["default_rotation_strategy"] = "metadata_only"
        data["automatic_file_deletion"] = False

        temp_path = f"{self.config_path}.tmp.{uuid.uuid4().hex}"
        try:
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(temp_path, self.config_path)
            return True
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            return False

    @staticmethod
    def validate_workspace(directory_path: Optional[str]) -> WorkspaceStatus:
        """
        Validates external workspace availability, write permissions, and disk space.
        Uses a safe disposable probe file to verify write access.
        """
        if not directory_path:
            return WorkspaceStatus(
                is_available=False,
                is_writable=False,
                error_message="No external workspace directory configured."
            )

        norm_path = os.path.normpath(directory_path)

        # 1. Existence and directory check
        if not os.path.exists(norm_path):
            return WorkspaceStatus(
                is_available=False,
                is_writable=False,
                error_message="External storage volume or directory is disconnected or not found."
            )

        if not os.path.isdir(norm_path):
            return WorkspaceStatus(
                is_available=False,
                is_writable=False,
                error_message="Specified workspace path is not a valid directory."
            )

        # 2. Disk capacity check
        try:
            usage = shutil.disk_usage(norm_path)
            free_bytes = usage.free
            total_bytes = usage.total
        except OSError as e:
            return WorkspaceStatus(
                is_available=False,
                is_writable=False,
                error_message=f"Unable to query storage capacity: {e}"
            )

        # 3. Safe write permission check using temporary probe
        probe_filename = f".rf_write_test_{uuid.uuid4().hex}.tmp"
        probe_path = os.path.join(norm_path, probe_filename)
        try:
            with open(probe_path, "wb") as pf:
                pf.write(b"ROTATEFLOW_WRITE_PROBE")
            if os.path.exists(probe_path):
                os.remove(probe_path)
            writable = True
        except (OSError, PermissionError) as e:
            return WorkspaceStatus(
                is_available=True,
                is_writable=False,
                free_bytes=free_bytes,
                total_bytes=total_bytes,
                error_message=f"Workspace volume is read-only or lacks write permission: {e}"
            )

        return WorkspaceStatus(
            is_available=True,
            is_writable=True,
            free_bytes=free_bytes,
            total_bytes=total_bytes,
            error_message=None
        )
