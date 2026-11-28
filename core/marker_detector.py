"""Fast lens-cover / black marker video detector and Goal Moment sequence classifier."""
import os
import re
import subprocess
from dataclasses import dataclass
from typing import List, Optional, Tuple, Dict
from storage.models import Job
from .metadata_extractor import MetadataExtractor


def natural_sort_key(text: str):
    """Natural sort key so C0002.MP4 sorts before C0010.MP4 and C0100.MP4."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text or "")]


@dataclass
class MarkerScanResult:
    """Visual scan outcome for a single clip."""
    filepath: str
    filename: str
    duration_seconds: Optional[float] = None
    edge_energy: Optional[float] = None
    is_marker: bool = False
    reason: str = ""


class MarkerDetector:
    """
    Detects short lens-covered / pure-black marker clips using FFmpeg.
    Combines container duration pre-filtering with Laplacian edge energy on keyframes
    so scanning 200-300 clips directly from an SD card stays fast and accurate.
    """

    DEFAULT_MAX_MARKER_DURATION = 10.0  # seconds
    DEFAULT_EDGE_THRESHOLD = 2.5        # Laplacian YAVG < 2.5 catches pure black (0.0) & hand-covered lens (~0.7-1.2)

    @classmethod
    def _parse_duration_seconds(cls, stderr_text: str) -> Optional[float]:
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr_text or "")
        if not m:
            return None
        try:
            hours = int(m.group(1))
            mins = int(m.group(2))
            secs = float(m.group(3))
            return hours * 3600 + mins * 60 + secs
        except ValueError:
            return None

    @classmethod
    def probe_duration_fast(cls, filepath: str, ffmpeg_bin: Optional[str] = None) -> Optional[float]:
        """Read container duration from header without decoding video frames."""
        ffmpeg = ffmpeg_bin or MetadataExtractor.find_ffmpeg()
        try:
            res = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", filepath],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return cls._parse_duration_seconds(res.stderr)
        except Exception:
            return None

    @classmethod
    def scan_clip(
        cls,
        filepath: str,
        max_marker_duration: float = DEFAULT_MAX_MARKER_DURATION,
        edge_threshold: float = DEFAULT_EDGE_THRESHOLD,
        known_duration: Optional[float] = None,
    ) -> MarkerScanResult:
        """
        Inspect a clip to determine if it is a lens-covered or pure-black marker clip.
        Step 1: Fast duration check; clips longer than max_marker_duration are immediately normal footage.
        Step 2: Decode up to 3 keyframes at 160px grayscale and measure Laplacian edge energy.
        """
        fname = os.path.basename(filepath)
        if not filepath or not os.path.isfile(filepath):
            return MarkerScanResult(filepath=filepath, filename=fname, is_marker=False, reason="File not found")

        ffmpeg = MetadataExtractor.find_ffmpeg()

        dur = known_duration
        if dur is None:
            dur = cls.probe_duration_fast(filepath, ffmpeg_bin=ffmpeg)

        if dur is not None and dur > max_marker_duration:
            return MarkerScanResult(
                filepath=filepath,
                filename=fname,
                duration_seconds=dur,
                edge_energy=None,
                is_marker=False,
                reason=f"Duration {dur:.1f}s > {max_marker_duration:.0f}s (normal footage)",
            )

        # Decode up to 3 keyframes with Laplacian edge filter
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-skip_frame", "nokey",
            "-i", filepath,
            "-vf", (
                "scale=160:-1,format=gray,"
                "convolution=0 -1 0 -1 4 -1 0 -1 0:0 -1 0 -1 4 -1 0 -1 0:"
                "0 -1 0 -1 4 -1 0 -1 0:0 -1 0 -1 4 -1 0 -1 0,"
                "signalstats,metadata=print:file=-"
            ),
            "-frames:v", "3",
            "-f", "null", "-",
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if dur is None:
                dur = cls._parse_duration_seconds(res.stderr)
            edges = [float(x) for x in re.findall(r"lavfi\.signalstats\.YAVG=([0-9.]+)", res.stdout)]
            if not edges:
                return MarkerScanResult(
                    filepath=filepath,
                    filename=fname,
                    duration_seconds=dur,
                    edge_energy=None,
                    is_marker=False,
                    reason="No decoded keyframe metrics",
                )
            avg_edge = sum(edges) / len(edges)
            is_marker = avg_edge < edge_threshold
            reason = (
                f"Marker detected (edge={avg_edge:.2f}, dur={dur:.2f}s)"
                if is_marker
                else f"Normal scene detail (edge={avg_edge:.2f})"
            )
            return MarkerScanResult(
                filepath=filepath,
                filename=fname,
                duration_seconds=dur,
                edge_energy=round(avg_edge, 3),
                is_marker=is_marker,
                reason=reason,
            )
        except Exception as e:
            return MarkerScanResult(
                filepath=filepath,
                filename=fname,
                duration_seconds=dur,
                is_marker=False,
                reason=f"Scan error: {e}",
            )

    @classmethod
    def classify_sequence(
        cls,
        jobs_and_scans: List[Tuple[Job, MarkerScanResult]],
        slowmo_album_id: int,
        goal_album_id: int,
    ) -> Dict[int, Tuple[str, Optional[int], Optional[float], Optional[float]]]:
        """
        Classify a batch of clips chronologically by filename using the 2-marker rule:
        - Any clip flagged as marker -> category='MARKER', album_id=None
        - Any non-marker clip immediately followed by TWO consecutive marker clips ->
          category='GOAL_MOMENT', album_id=goal_album_id
        - All other non-marker clips -> category='SLOWMO', album_id=slowmo_album_id

        Returns mapping: job.id -> (clip_category, target_album_id, edge_energy, duration)
        """
        ordered = sorted(
            jobs_and_scans,
            key=lambda pair: natural_sort_key(pair[0].original_filename),
        )

        is_marker_flags = [scan.is_marker for _, scan in ordered]
        classifications: Dict[int, Tuple[str, Optional[int], Optional[float], Optional[float]]] = {}

        n = len(ordered)
        for i, (job, scan) in enumerate(ordered):
            if job.id is None:
                continue

            if is_marker_flags[i]:
                classifications[job.id] = ("MARKER", None, scan.edge_energy, scan.duration_seconds)
            elif (
                i + 2 < n
                and is_marker_flags[i + 1]
                and is_marker_flags[i + 2]
            ):
                classifications[job.id] = ("GOAL_MOMENT", goal_album_id, scan.edge_energy, scan.duration_seconds)
            else:
                classifications[job.id] = ("SLOWMO", slowmo_album_id, scan.edge_energy, scan.duration_seconds)

        return classifications
