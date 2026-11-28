"""File validation engine for incoming media files in RotateFlow."""
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Set, Tuple


SUPPORTED_EXTENSIONS: Set[str] = {".mp4", ".mov"}


@dataclass
class ValidationResult:
    """Outcome of inspecting a candidate video file."""
    path: str
    filename: str
    is_valid: bool
    file_size: int = 0
    file_extension: str = ""
    error_message: Optional[str] = None

    @property
    def formatted_size(self) -> str:
        """Returns human-readable file size."""
        size_bytes = float(self.file_size)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size_bytes < 1024.0 or unit == "TB":
                if unit == "B":
                    return f"{int(size_bytes)} {unit}"
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{self.file_size} B"


class FileValidator:
    """Read-only validator for video files dragged from Finder or SD Cards."""

    @staticmethod
    def validate_file(file_path: str) -> ValidationResult:
        """Thoroughly inspect a single file path without modifying it."""
        norm_path = os.path.normpath(file_path)
        filename = os.path.basename(norm_path)

        # 1. Check path existence
        if not os.path.exists(norm_path):
            return ValidationResult(
                path=norm_path,
                filename=filename,
                is_valid=False,
                error_message="File does not exist or was removed"
            )

        # 2. Check if regular file (not directory, socket, or device node)
        if not os.path.isfile(norm_path):
            return ValidationResult(
                path=norm_path,
                filename=filename,
                is_valid=False,
                error_message="Path is a directory or special device file"
            )

        # 3. Check extension
        ext = os.path.splitext(norm_path)[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            return ValidationResult(
                path=norm_path,
                filename=filename,
                is_valid=False,
                file_extension=ext,
                error_message=f"Unsupported format '{ext}'. Only .mp4 and .mov are accepted."
            )

        # 4. Check readability permissions
        if not os.access(norm_path, os.R_OK):
            return ValidationResult(
                path=norm_path,
                filename=filename,
                is_valid=False,
                file_extension=ext,
                error_message="File is not readable (check permissions or SD card mount)"
            )

        # 5. Check file size
        try:
            size = os.path.getsize(norm_path)
            if size == 0:
                return ValidationResult(
                    path=norm_path,
                    filename=filename,
                    is_valid=False,
                    file_size=0,
                    file_extension=ext,
                    error_message="File is empty (0 bytes)"
                )
        except OSError as e:
            return ValidationResult(
                path=norm_path,
                filename=filename,
                is_valid=False,
                file_extension=ext,
                error_message=f"Unable to read file size: {e}"
            )

        return ValidationResult(
            path=norm_path,
            filename=filename,
            is_valid=True,
            file_size=size,
            file_extension=ext,
            error_message=None
        )

    @classmethod
    def validate_batch(cls, paths: List[str], existing_paths: Optional[Set[str]] = None) -> Tuple[List[ValidationResult], List[ValidationResult], List[str]]:
        """
        Validate a batch of candidate paths.
        Returns:
            (valid_results, invalid_results, duplicate_paths)
        """
        existing = existing_paths or set()
        seen_in_batch: Set[str] = set()
        valid: List[ValidationResult] = []
        invalid: List[ValidationResult] = []
        duplicates: List[str] = []

        for p in paths:
            norm = os.path.normpath(p)
            if norm in existing or norm in seen_in_batch:
                duplicates.append(norm)
                continue
            seen_in_batch.add(norm)

            res = cls.validate_file(norm)
            if res.is_valid:
                valid.append(res)
            else:
                invalid.append(res)

        return valid, invalid, duplicates
