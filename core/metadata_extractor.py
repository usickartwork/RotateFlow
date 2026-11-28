"""Deep media metadata analysis, stream-specific parsing, and confidence-rated rotation detection."""
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any, List, Tuple
from storage.models import RotationConfidence


@dataclass
class MediaMetadata:
    """Structured inspection results for a staged video file."""
    container_format: str = "unknown"
    file_size: int = 0
    duration: Optional[float] = None
    bitrate: Optional[int] = None
    creation_time: Optional[str] = None

    # Video properties
    has_video: bool = False
    video_codec: Optional[str] = None
    pixel_format: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    resolution: Optional[str] = None
    fps: Optional[float] = None
    video_stream_index: Optional[int] = None
    total_video_streams: int = 0
    is_ambiguous_primary_video: bool = False

    # Audio properties
    has_audio: bool = False
    audio_codec: Optional[str] = None
    audio_stream_count: int = 0
    audio_stream_index: Optional[int] = None
    data_stream_count: int = 0

    # Rotation inspection & explicit confidence
    display_matrix_rotation: Optional[int] = None
    metadata_tag_rotation: Optional[int] = None
    existing_rotation: Optional[int] = None
    rotation_source: str = "none"  # 'display_matrix', 'legacy_tag', 'none', 'conflicting', 'invalid', 'ambiguous'
    rotation_confidence: RotationConfidence = RotationConfidence.MISSING
    rotation_needed: Optional[bool] = None

    # Diagnostics & diagnostics preservation
    is_valid_video: bool = False
    error_message: Optional[str] = None
    raw_data: Optional[Dict[str, Any]] = None

    def to_json(self) -> str:
        d = asdict(self)
        d.pop("raw_data", None)
        if self.rotation_confidence:
            d["rotation_confidence"] = self.rotation_confidence.value
        return json.dumps(d, indent=2)


class MetadataExtractor:
    """Extracts container and stream metadata using FFprobe or stream-scoped FFmpeg parsing."""

    FFMPEG_FALLBACK_PATH = "/Users/filius/.local/bin/ffmpeg"

    @classmethod
    def find_ffprobe(cls) -> Optional[str]:
        """Locates ffprobe binary in PATH or common locations."""
        probe_path = shutil.which("ffprobe")
        if probe_path:
            return probe_path
        user_local = os.path.expanduser("~/.local/bin/ffprobe")
        if os.path.isfile(user_local) and os.access(user_local, os.X_OK):
            return user_local
        return None

    @classmethod
    def find_ffmpeg(cls) -> str:
        """Locates verified ffmpeg binary."""
        p = shutil.which("ffmpeg")
        if p:
            return p
        if os.path.isfile(cls.FFMPEG_FALLBACK_PATH):
            return cls.FFMPEG_FALLBACK_PATH
        return "ffmpeg"

    @classmethod
    def extract_metadata(cls, file_path: str) -> MediaMetadata:
        """Inspects a staged video file and returns structured MediaMetadata."""
        if not os.path.isfile(file_path):
            return MediaMetadata(
                is_valid_video=False,
                error_message=f"File does not exist: {file_path}",
                rotation_confidence=RotationConfidence.MISSING
            )

        ffprobe_bin = cls.find_ffprobe()
        if ffprobe_bin:
            try:
                return cls._extract_via_ffprobe(ffprobe_bin, file_path)
            except Exception:
                pass

        # Native stream-scoped fallback using verified FFmpeg binary
        return cls._extract_via_ffmpeg(cls.find_ffmpeg(), file_path)

    @classmethod
    def _extract_via_ffprobe(cls, ffprobe_bin: str, file_path: str) -> MediaMetadata:
        """Runs ffprobe with JSON output."""
        cmd = [
            ffprobe_bin,
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            file_path
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)
        data = json.loads(res.stdout)
        return cls._parse_probe_data(data, file_path)

    @classmethod
    def _extract_via_ffmpeg(cls, ffmpeg_bin: str, file_path: str) -> MediaMetadata:
        """
        Extracts metadata by parsing individual stream blocks from ffmpeg -i stderr.
        Guarantees that rotation metadata is scoped strictly to the selected primary video stream.
        """
        cmd = [ffmpeg_bin, "-i", file_path]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        stderr = res.stderr

        meta = MediaMetadata()
        meta.file_size = os.path.getsize(file_path) if os.path.exists(file_path) else 0

        # Container format
        m_input = re.search(r"Input #0,\s*([^,\n]+)", stderr)
        if m_input:
            meta.container_format = m_input.group(1).strip()

        # Duration and bitrate
        m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", stderr)
        if m_dur:
            hrs = int(m_dur.group(1))
            mins = int(m_dur.group(2))
            secs = float(m_dur.group(3))
            meta.duration = hrs * 3600 + mins * 60 + secs

        m_br = re.search(r"bitrate:\s*(\d+)\s*kb/s", stderr)
        if m_br:
            meta.bitrate = int(m_br.group(1)) * 1000

        # Creation time
        m_created = re.search(r"creation_time\s*:\s*([^\n\r]+)", stderr)
        if m_created:
            meta.creation_time = m_created.group(1).strip()

        # Parse individual stream blocks
        # Each stream block begins with 'Stream #<file>:<stream>' and ends before the next Stream or top-level marker
        stream_pattern = r"(?:^|\n)\s*Stream #(\d+):(\d+)(?:\[0x\w+\])?(?:\([^)]*\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*(.*?)(?=\n\s*Stream #\d+:\d+|\n\S|\Z)"
        parsed_streams = []

        for m in re.finditer(stream_pattern, stderr, re.DOTALL):
            f_idx = int(m.group(1))
            s_idx = int(m.group(2))
            s_type = m.group(3)
            s_body = m.group(4)
            parsed_streams.append({
                "stream_index": s_idx,
                "file_index": f_idx,
                "type": s_type,
                "body": s_body,
            })

        video_streams = [s for s in parsed_streams if s["type"] == "Video"]
        audio_streams = [s for s in parsed_streams if s["type"] == "Audio"]
        data_streams = [s for s in parsed_streams if s["type"] == "Data"]

        meta.total_video_streams = len(video_streams)
        meta.audio_stream_count = len(audio_streams)
        meta.data_stream_count = len(data_streams)

        # Audio stream extraction
        if audio_streams:
            meta.has_audio = True
            primary_audio = audio_streams[0]
            meta.audio_stream_index = primary_audio["stream_index"]
            m_acodec = re.match(r"^([a-zA-Z0-9_-]+)", primary_audio["body"])
            if m_acodec:
                meta.audio_codec = m_acodec.group(1).lower()

        # Video stream extraction & primary selection
        if not video_streams:
            meta.has_video = False
            meta.is_valid_video = False
            meta.error_message = "No video stream found in media file."
            meta.rotation_confidence = RotationConfidence.MISSING
            meta.rotation_needed = None
            return meta

        meta.has_video = True

        # Resolve primary video stream if multiple exist
        primary_video, is_ambiguous = cls._select_primary_video_stream(video_streams)
        meta.is_ambiguous_primary_video = is_ambiguous

        if is_ambiguous:
            meta.video_stream_index = primary_video["stream_index"]
            meta.is_valid_video = True
            meta.rotation_confidence = RotationConfidence.UNPARSEABLE
            meta.rotation_source = "ambiguous_multiple_video_streams"
            meta.rotation_needed = False
            meta.error_message = (
                f"Multiple ({len(video_streams)}) video streams detected without unambiguous default program. "
                "Manual review required."
            )
            cls._extract_video_stream_properties(primary_video["body"], meta)
            return meta

        # Process chosen primary video stream
        meta.video_stream_index = primary_video["stream_index"]
        cls._extract_video_stream_properties(primary_video["body"], meta)

        # STREAM-SPECIFIC ROTATION EXTRACTION
        # Strictly extract displaymatrix and rotate tag from the primary video stream block only!
        v_body = primary_video["body"]

        m_dm = re.search(r"displaymatrix:\s*rotation of\s*([-\d.]+)\s*degrees", v_body)
        if m_dm:
            try:
                meta.display_matrix_rotation = int(round(float(m_dm.group(1))))
            except ValueError:
                meta.rotation_confidence = RotationConfidence.UNPARSEABLE

        m_rot = re.search(r"rotate\s*:\s*([-\d]+)", v_body)
        if m_rot:
            try:
                meta.metadata_tag_rotation = int(m_rot.group(1))
            except ValueError:
                meta.rotation_confidence = RotationConfidence.UNPARSEABLE

        # Evaluate rotation intent with strict confidence state (no dimension heuristics)
        cls._evaluate_rotation_confidence(meta)

        meta.is_valid_video = meta.width is not None and meta.height is not None
        return meta

    @classmethod
    def _select_primary_video_stream(cls, video_streams: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
        """
        Selects the primary video stream.
        Filters out attached pictures/thumbnails. If multiple non-attachment streams remain without
        a distinct default, returns (first_stream, is_ambiguous=True).
        """
        if len(video_streams) == 1:
            return video_streams[0], False

        # Filter out attached pictures / thumbnails (e.g. cover art, poster)
        main_candidates = []
        for vs in video_streams:
            body = vs["body"].lower()
            if "attached pic" in body or "(attached pic)" in body:
                continue
            # Also check if codec is mjpeg or png with small duration/resolution often used as cover
            if "mjpeg" in body and "thumbnail" in body:
                continue
            main_candidates.append(vs)

        if len(main_candidates) == 1:
            return main_candidates[0], False

        if not main_candidates:
            # All streams were attachments or unknown
            return video_streams[0], True

        # Check for stream flagged as (default)
        default_candidates = [s for s in main_candidates if "(default)" in s["body"]]
        if len(default_candidates) == 1:
            return default_candidates[0], False

        # Multiple legitimate video streams without clear default -> ambiguous
        return main_candidates[0], True

    @classmethod
    def _extract_video_stream_properties(cls, v_body: str, meta: MediaMetadata) -> None:
        """Extracts resolution, codec, pix_fmt, and fps from a stream body string."""
        m_vcodec = re.match(r"^([a-zA-Z0-9_-]+)", v_body)
        if m_vcodec:
            meta.video_codec = m_vcodec.group(1).lower()

        m_res = re.search(r"(\d{2,5})x(\d{2,5})", v_body)
        if m_res:
            meta.width = int(m_res.group(1))
            meta.height = int(m_res.group(2))
            meta.resolution = f"{meta.width}x{meta.height}"

        m_pix = re.search(r",\s*([a-zA-Z0-9]+(?:\([a-z]+\))?),\s*\d+x\d+", v_body)
        if m_pix:
            meta.pixel_format = m_pix.group(1)

        m_fps = re.search(r"(\d+(?:\.\d+)?)\s*fps", v_body)
        if m_fps:
            try:
                meta.fps = float(m_fps.group(1))
            except ValueError:
                pass

    @classmethod
    def _parse_probe_data(cls, data: Dict[str, Any], file_path: str) -> MediaMetadata:
        """Parses ffprobe JSON output with strict stream scoping."""
        meta = MediaMetadata()
        meta.file_size = os.path.getsize(file_path) if os.path.exists(file_path) else 0

        fmt = data.get("format", {})
        meta.container_format = fmt.get("format_name", "unknown")
        if "duration" in fmt:
            try:
                meta.duration = float(fmt["duration"])
            except ValueError:
                pass
        if "bit_rate" in fmt:
            try:
                meta.bitrate = int(fmt["bit_rate"])
            except ValueError:
                pass

        tags = fmt.get("tags", {})
        meta.creation_time = tags.get("creation_time")

        all_streams = data.get("streams", [])
        video_streams = [s for s in all_streams if s.get("codec_type") == "video"]
        audio_streams = [s for s in all_streams if s.get("codec_type") == "audio"]
        data_streams = [s for s in all_streams if s.get("codec_type") == "data"]

        meta.total_video_streams = len(video_streams)
        meta.audio_stream_count = len(audio_streams)
        meta.data_stream_count = len(data_streams)

        if audio_streams:
            meta.has_audio = True
            primary_audio = audio_streams[0]
            meta.audio_stream_index = primary_audio.get("index")
            meta.audio_codec = primary_audio.get("codec_name")

        if not video_streams:
            meta.has_video = False
            meta.is_valid_video = False
            meta.error_message = "No video stream found in media file."
            meta.rotation_confidence = RotationConfidence.MISSING
            meta.rotation_needed = None
            return meta

        meta.has_video = True

        # Check for multiple video streams
        primary_video = video_streams[0]
        if len(video_streams) > 1:
            non_disposition_attached = [
                s for s in video_streams
                if not s.get("disposition", {}).get("attached_pic", 0)
            ]
            if len(non_disposition_attached) == 1:
                primary_video = non_disposition_attached[0]
            elif len(non_disposition_attached) > 1:
                # Ambiguous
                meta.is_ambiguous_primary_video = True
                meta.rotation_confidence = RotationConfidence.UNPARSEABLE
                meta.rotation_source = "ambiguous_multiple_video_streams"
                meta.error_message = f"Multiple ({len(video_streams)}) video streams detected. Manual review required."

        meta.video_stream_index = primary_video.get("index")
        meta.video_codec = primary_video.get("codec_name")
        meta.pixel_format = primary_video.get("pix_fmt")
        meta.width = primary_video.get("width")
        meta.height = primary_video.get("height")
        if meta.width and meta.height:
            meta.resolution = f"{meta.width}x{meta.height}"

        r_frame_rate = primary_video.get("r_frame_rate", "")
        if "/" in r_frame_rate:
            try:
                num, den = r_frame_rate.split("/")
                if float(den) > 0:
                    meta.fps = round(float(num) / float(den), 2)
            except ValueError:
                pass

        if meta.is_ambiguous_primary_video:
            meta.is_valid_video = True
            return meta

        # Stream-scoped side data and tag inspection
        for sd in primary_video.get("side_data_list", []):
            if "rotation" in sd:
                try:
                    meta.display_matrix_rotation = int(round(float(sd["rotation"])))
                except ValueError:
                    meta.rotation_confidence = RotationConfidence.UNPARSEABLE

        s_tags = primary_video.get("tags", {})
        if "rotate" in s_tags:
            try:
                meta.metadata_tag_rotation = int(s_tags["rotate"])
            except ValueError:
                meta.rotation_confidence = RotationConfidence.UNPARSEABLE

        cls._evaluate_rotation_confidence(meta)
        meta.is_valid_video = meta.width is not None and meta.height is not None
        return meta

    @staticmethod
    def _normalize_angle(angle: int) -> int:
        """Normalizes an angle to [0, 359] degrees."""
        return (angle % 360 + 360) % 360

    @classmethod
    def _evaluate_rotation_intent(cls, meta: MediaMetadata) -> None:
        """Alias for _evaluate_rotation_confidence for backwards compatibility."""
        cls._evaluate_rotation_confidence(meta)

    @classmethod
    def _evaluate_rotation_confidence(cls, meta: MediaMetadata) -> None:
        """
        Strict confidence-rated rotation evaluation.
        Zero dimension-based heuristics: pixel aspect ratio never determines rotation.
        """
        if meta.rotation_confidence == RotationConfidence.UNPARSEABLE:
            meta.rotation_needed = False
            return

        dm_rot = meta.display_matrix_rotation
        tag_rot = meta.metadata_tag_rotation

        # 1. Check for non-orthogonal angles (UNSUPPORTED)
        for r in [dm_rot, tag_rot]:
            if r is not None and (r % 90 != 0):
                meta.existing_rotation = r
                meta.rotation_source = "invalid"
                meta.rotation_confidence = RotationConfidence.UNSUPPORTED
                meta.rotation_needed = False
                meta.error_message = f"Unsupported non-orthogonal rotation angle: {r}°"
                return

        norm_dm = cls._normalize_angle(dm_rot) if dm_rot is not None else None
        norm_tag = cls._normalize_angle(tag_rot) if tag_rot is not None else None

        # 2. Check for conflicting metadata sources (CONFLICTING)
        if norm_dm is not None and norm_tag is not None:
            if norm_dm != norm_tag:
                meta.existing_rotation = norm_dm
                meta.rotation_source = "conflicting"
                meta.rotation_confidence = RotationConfidence.CONFLICTING
                meta.rotation_needed = False
                meta.error_message = (
                    f"Conflicting rotation metadata: display matrix specifies {norm_dm}°, "
                    f"while metadata tag specifies {norm_tag}°. Manual review required."
                )
                return
            # Both agree on same normalized angle
            active_angle = norm_dm
            active_source = "display_matrix"
        elif norm_dm is not None:
            active_angle = norm_dm
            active_source = "display_matrix"
        elif norm_tag is not None:
            active_angle = norm_tag
            active_source = "legacy_tag"
        else:
            # 3. Missing metadata (MISSING) - MUST NEVER BECOME 0° SILENTLY
            meta.existing_rotation = None
            meta.rotation_source = "none"
            meta.rotation_confidence = RotationConfidence.MISSING
            meta.rotation_needed = None  # No metadata; does not invent a rotation requirement
            return

        meta.existing_rotation = active_angle
        meta.rotation_source = active_source

        # 4. Confirmed rotation or confirmed zero
        if active_angle == 0:
            meta.rotation_confidence = RotationConfidence.CONFIRMED_ZERO
            # Explicitly confirmed unrotated: candidate for Rotate Left 90° CCW
            meta.rotation_needed = True
        elif active_angle == 270:
            meta.rotation_confidence = RotationConfidence.CONFIRMED_ROTATION
            # Already rotated 90° CCW (+270° or -90°): prevent double-rotation
            meta.rotation_needed = False
        else:
            meta.rotation_confidence = RotationConfidence.CONFIRMED_ROTATION
            # Valid 90° or 180° rotation detected
            meta.rotation_needed = True
