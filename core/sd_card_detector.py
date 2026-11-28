"""Automatic mounted camera SD card detector for macOS /Volumes and Windows drives."""
import os
import platform
import string
from dataclasses import dataclass
from typing import List
from .marker_detector import natural_sort_key


SUPPORTED_VIDEO_EXTS = {".mp4", ".mov"}


@dataclass
class DetectedSDCard:
    """Represents a detected camera SD card volume containing video footage."""
    volume_name: str
    volume_path: str
    clip_directory: str
    video_files: List[str]
    total_bytes: int

    @property
    def formatted_size(self) -> str:
        size = float(self.total_bytes)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if size < 1024.0 or unit == "TB":
                return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{self.total_bytes} B"


class SDCardDetector:
    """Detects mounted Sony / standard camera SD cards and enumerates video clips safely (read-only)."""

    @classmethod
    def scan_mounted_sd_cards(cls, volumes_root: str = "/Volumes") -> List[DetectedSDCard]:
        """Scan mounted volumes for Sony M4ROOT/CLIP or DCIM camera footage."""
        detected: List[DetectedSDCard] = []

        # Windows drive scanning (e.g. D:\, E:\, etc.)
        if platform.system() == "Windows" and (volumes_root == "/Volumes" or not os.path.isdir(volumes_root)):
            for letter in string.ascii_uppercase:
                if letter == "C":
                    continue
                drive_root = f"{letter}:\\"
                if not os.path.isdir(drive_root):
                    continue

                sony_clip_dir = os.path.join(drive_root, "PRIVATE", "M4ROOT", "CLIP")
                if os.path.isdir(sony_clip_dir):
                    files = cls._collect_videos(sony_clip_dir, recursive=False)
                    if files:
                        total_bytes = sum(cls._safe_size(f) for f in files)
                        detected.append(DetectedSDCard(
                            volume_name=f"Drive {letter}:",
                            volume_path=drive_root,
                            clip_directory=sony_clip_dir,
                            video_files=files,
                            total_bytes=total_bytes,
                        ))
                        continue

                dcim_dir = os.path.join(drive_root, "DCIM")
                if os.path.isdir(dcim_dir):
                    files = cls._collect_videos(dcim_dir, recursive=True)
                    if files:
                        total_bytes = sum(cls._safe_size(f) for f in files)
                        detected.append(DetectedSDCard(
                            volume_name=f"Drive {letter}:",
                            volume_path=drive_root,
                            clip_directory=dcim_dir,
                            video_files=files,
                            total_bytes=total_bytes,
                        ))
            return detected

        if not os.path.isdir(volumes_root):
            return detected

        try:
            entries = sorted(os.listdir(volumes_root))
        except OSError:
            return detected

        for name in entries:
            vol_path = os.path.join(volumes_root, name)
            # Skip root Macintosh HD symlink or non-directories
            if os.path.islink(vol_path) and os.path.realpath(vol_path) == "/":
                continue
            if not os.path.isdir(vol_path):
                continue

            # 1. Sony XAVC S path: PRIVATE/M4ROOT/CLIP
            sony_clip_dir = os.path.join(vol_path, "PRIVATE", "M4ROOT", "CLIP")
            if os.path.isdir(sony_clip_dir):
                files = cls._collect_videos(sony_clip_dir, recursive=False)
                if files:
                    total_bytes = sum(cls._safe_size(f) for f in files)
                    detected.append(DetectedSDCard(
                        volume_name=name,
                        volume_path=vol_path,
                        clip_directory=sony_clip_dir,
                        video_files=files,
                        total_bytes=total_bytes,
                    ))
                    continue

            # 2. Standard camera DCIM folder
            dcim_dir = os.path.join(vol_path, "DCIM")
            if os.path.isdir(dcim_dir):
                files = cls._collect_videos(dcim_dir, recursive=True)
                if files:
                    total_bytes = sum(cls._safe_size(f) for f in files)
                    detected.append(DetectedSDCard(
                        volume_name=name,
                        volume_path=vol_path,
                        clip_directory=dcim_dir,
                        video_files=files,
                        total_bytes=total_bytes,
                    ))

        return detected

    @classmethod
    def _collect_videos(cls, root_dir: str, recursive: bool = False) -> List[str]:
        found: List[str] = []
        try:
            if recursive:
                for root, _dirs, files in os.walk(root_dir):
                    for f in files:
                        if f.startswith("._"):
                            continue
                        if os.path.splitext(f)[1].lower() in SUPPORTED_VIDEO_EXTS:
                            found.append(os.path.join(root, f))
            else:
                for f in os.listdir(root_dir):
                    if f.startswith("._"):
                        continue
                    fp = os.path.join(root_dir, f)
                    if os.path.isfile(fp) and os.path.splitext(f)[1].lower() in SUPPORTED_VIDEO_EXTS:
                        found.append(fp)
        except OSError:
            return []

        return sorted(found, key=lambda p: natural_sort_key(os.path.basename(p)))

    @staticmethod
    def _safe_size(path: str) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
