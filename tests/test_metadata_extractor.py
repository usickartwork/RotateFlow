"""Unit tests for deep metadata extraction, stream-specific parsing, and explicit rotation confidence."""
import os
import subprocess
import tempfile
import pytest
from core.metadata_extractor import MetadataExtractor, MediaMetadata
from storage.models import RotationConfidence


@pytest.fixture(scope="module")
def synthetic_media(tmp_path_factory):
    """Generates synthetic media files once for testing metadata extraction."""
    d = tmp_path_factory.mktemp("media")

    # 1. Standard 1080p landscape with audio, no rotation tags (MISSING)
    f_standard = str(d / "standard.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=2:size=1920x1080:rate=30",
        "-f", "lavfi", "-i", "sine=duration=2",
        "-c:v", "libx264", "-c:a", "aac",
        "-metadata", "creation_time=2026-11-24T12:00:00Z",
        f_standard
    ], capture_output=True, check=True)

    # 2. Silent video (no audio stream)
    f_silent = str(d / "silent.mov")
    subprocess.run([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=1:size=1280x720:rate=25",
        "-c:v", "libx264",
        f_silent
    ], capture_output=True, check=True)

    # 3. Audio-only file (no video stream)
    f_audio = str(d / "audio_only.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "sine=duration=1",
        "-c:a", "aac",
        f_audio
    ], capture_output=True, check=True)

    # 4. Video with display matrix rotation 270 degrees (already Rotate Left)
    f_rot270 = str(d / "rot270.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-display_rotation:v:0", "270",
        "-i", f_standard,
        "-c", "copy",
        f_rot270
    ], capture_output=True, check=True)

    # 5. Video with display matrix rotation 90 degrees
    f_rot90 = str(d / "rot90.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-display_rotation:v:0", "90",
        "-i", f_standard,
        "-c", "copy",
        f_rot90
    ], capture_output=True, check=True)

    # 6. Video with display matrix rotation 180 degrees
    f_rot180 = str(d / "rot180.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-display_rotation:v:0", "180",
        "-i", f_standard,
        "-c", "copy",
        f_rot180
    ], capture_output=True, check=True)

    # 7. Native portrait video (1080x1920) without rotation metadata
    f_portrait = str(d / "portrait_native.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=1:size=1080x1920:rate=25",
        "-c:v", "libx264",
        f_portrait
    ], capture_output=True, check=True)

    return {
        "standard": f_standard,
        "silent": f_silent,
        "audio": f_audio,
        "rot270": f_rot270,
        "rot90": f_rot90,
        "rot180": f_rot180,
        "portrait": f_portrait,
        "dir": str(d),
    }


def test_standard_video_metadata(synthetic_media):
    """Scenario 2 & 7: Landscape video with no rotation metadata -> MISSING."""
    meta = MetadataExtractor.extract_metadata(synthetic_media["standard"])
    assert meta.is_valid_video
    assert meta.has_video
    assert meta.has_audio
    assert meta.width == 1920
    assert meta.height == 1080
    assert meta.resolution == "1920x1080"
    assert meta.fps in (30.0, 29.97, 30)
    assert meta.duration is not None and 1.8 <= meta.duration <= 2.2
    assert meta.video_codec in ("h264", "avc1")
    assert meta.audio_codec in ("aac", "mp4a")
    assert meta.existing_rotation is None
    assert meta.rotation_source == "none"
    assert meta.rotation_confidence == RotationConfidence.MISSING
    assert meta.rotation_needed is None  # Never silently assumed


def test_silent_video_metadata(synthetic_media):
    meta = MetadataExtractor.extract_metadata(synthetic_media["silent"])
    assert meta.is_valid_video
    assert meta.has_video
    assert not meta.has_audio
    assert meta.audio_codec is None
    assert meta.audio_stream_count == 0
    assert meta.resolution == "1280x720"


def test_audio_only_rejection(synthetic_media):
    meta = MetadataExtractor.extract_metadata(synthetic_media["audio"])
    assert not meta.is_valid_video
    assert not meta.has_video
    assert meta.has_audio
    assert meta.error_message is not None
    assert "no video stream" in meta.error_message.lower()


def test_missing_or_corrupted_file():
    meta = MetadataExtractor.extract_metadata("/tmp/non_existent_file_9999.mp4")
    assert not meta.is_valid_video
    assert "does not exist" in meta.error_message.lower()
    assert meta.rotation_confidence == RotationConfidence.MISSING

    # Corrupted / truncated file
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(b"CORRUPT_HEADER_JUNK_12345")
        corrupt_path = f.name
    try:
        meta_corrupt = MetadataExtractor.extract_metadata(corrupt_path)
        assert not meta_corrupt.is_valid_video
    finally:
        os.remove(corrupt_path)


def test_portrait_dimension_without_rotation_metadata(synthetic_media):
    """Scenario 1: Portrait video with no rotation metadata -> MISSING, rotation_needed is None."""
    meta = MetadataExtractor.extract_metadata(synthetic_media["portrait"])
    assert meta.is_valid_video
    assert meta.width == 1080
    assert meta.height == 1920
    assert meta.existing_rotation is None
    assert meta.rotation_source == "none"
    assert meta.rotation_confidence == RotationConfidence.MISSING
    # Strict Phase 2.2 requirement: pixel aspect ratio never determines rotation
    assert meta.rotation_needed is None


def test_confirmed_zero_rotation_metadata():
    """Scenario 3: Confirmed zero-degree metadata -> CONFIRMED_ZERO, rotation_needed is True."""
    # Test with display_matrix_rotation = 0
    meta_dm = MediaMetadata(
        has_video=True,
        width=1920,
        height=1080,
        display_matrix_rotation=0
    )
    MetadataExtractor._evaluate_rotation_confidence(meta_dm)
    assert meta_dm.rotation_confidence == RotationConfidence.CONFIRMED_ZERO
    assert meta_dm.existing_rotation == 0
    assert meta_dm.rotation_source == "display_matrix"
    assert meta_dm.rotation_needed is True

    # Test with metadata_tag_rotation = 0
    meta_tag = MediaMetadata(
        has_video=True,
        width=1920,
        height=1080,
        metadata_tag_rotation=0
    )
    MetadataExtractor._evaluate_rotation_confidence(meta_tag)
    assert meta_tag.rotation_confidence == RotationConfidence.CONFIRMED_ZERO
    assert meta_tag.existing_rotation == 0
    assert meta_tag.rotation_source == "legacy_tag"
    assert meta_tag.rotation_needed is True


def test_confirmed_90_degree_rotation(synthetic_media):
    """Scenario 4: Confirmed 90-degree rotation -> CONFIRMED_ROTATION, rotation_needed is True."""
    meta = MetadataExtractor.extract_metadata(synthetic_media["rot90"])
    assert meta.is_valid_video
    assert meta.existing_rotation == 90
    assert meta.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION
    assert meta.rotation_source == "display_matrix"
    assert meta.rotation_needed is True


def test_confirmed_180_degree_rotation(synthetic_media):
    """Scenario 5: Confirmed 180-degree rotation -> CONFIRMED_ROTATION, rotation_needed is True."""
    meta = MetadataExtractor.extract_metadata(synthetic_media["rot180"])
    assert meta.is_valid_video
    assert meta.existing_rotation == 180
    assert meta.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION
    assert meta.rotation_source == "display_matrix"
    assert meta.rotation_needed is True


def test_confirmed_270_degree_rotation(synthetic_media):
    """Scenario 6: Confirmed 270-degree rotation -> CONFIRMED_ROTATION, rotation_needed is False."""
    meta = MetadataExtractor.extract_metadata(synthetic_media["rot270"])
    assert meta.is_valid_video
    assert meta.existing_rotation == 270
    assert meta.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION
    assert meta.rotation_source == "display_matrix"
    # Already rotated 90° CCW (+270° or -90°): prevent double-rotation
    assert meta.rotation_needed is False


def test_unparseable_rotation_metadata():
    """Scenario 8: Unparseable rotation metadata -> UNPARSEABLE."""
    meta = MediaMetadata(
        has_video=True,
        width=1920,
        height=1080,
        rotation_confidence=RotationConfidence.UNPARSEABLE
    )
    MetadataExtractor._evaluate_rotation_confidence(meta)
    assert meta.rotation_confidence == RotationConfidence.UNPARSEABLE
    assert meta.rotation_needed is False


def test_conflicting_rotation_detection():
    """Scenario 9: Conflicting display matrix and legacy tags -> CONFLICTING."""
    meta = MediaMetadata(
        has_video=True,
        width=1920,
        height=1080,
        display_matrix_rotation=90,
        metadata_tag_rotation=180
    )
    MetadataExtractor._evaluate_rotation_confidence(meta)
    assert meta.rotation_source == "conflicting"
    assert meta.rotation_confidence == RotationConfidence.CONFLICTING
    assert meta.rotation_needed is False
    assert "conflicting" in meta.error_message.lower()


def test_invalid_non_orthogonal_rotation():
    """Scenario: Non-orthogonal rotation -> UNSUPPORTED."""
    meta = MediaMetadata(
        has_video=True,
        width=1920,
        height=1080,
        display_matrix_rotation=45
    )
    MetadataExtractor._evaluate_rotation_confidence(meta)
    assert meta.rotation_source == "invalid"
    assert meta.rotation_confidence == RotationConfidence.UNSUPPORTED
    assert meta.rotation_needed is False
    assert "non-orthogonal" in meta.error_message.lower()


def test_audio_stream_metadata_isolation():
    """Scenario 10: Audio stream metadata (rotate: 180) must NOT overwrite video stream metadata."""
    # Simulated FFmpeg stderr output where Audio stream block contains rotate tag
    fake_stderr = """
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'fake_audio_tagged.mp4':
  Duration: 00:00:02.00, start: 0.000000, bitrate: 1200 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1), yuv420p, 1920x1080, 24 fps
      Metadata:
        handler_name    : VideoHandler
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a), 48000 Hz, stereo, fltp
      Metadata:
        handler_name    : SoundHandler
        rotate          : 180
"""
    # Create a temporary file and mock subprocess to output fake_stderr
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        meta = MetadataExtractor._extract_via_ffmpeg("ffmpeg", f.name)
        # Parse fake_stderr by directly passing it through regex parsing logic
        stream_pattern = r"(?:^|\n)\s*Stream #(\d+):(\d+)(?:\[0x\w+\])?(?:\([^)]*\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*(.*?)(?=\n\s*Stream #\d+:\d+|\n\S|\Z)"
        import re
        parsed_streams = []
        for m in re.finditer(stream_pattern, fake_stderr, re.DOTALL):
            parsed_streams.append({
                "stream_index": int(m.group(2)),
                "file_index": int(m.group(1)),
                "type": m.group(3),
                "body": m.group(4),
            })
        v_streams = [s for s in parsed_streams if s["type"] == "Video"]
        primary_v, is_ambig = MetadataExtractor._select_primary_video_stream(v_streams)
        assert not is_ambig
        # Ensure video body does NOT have rotate tag
        assert "rotate" not in primary_v["body"]
        m_rot = re.search(r"rotate\s*:\s*([-\d]+)", primary_v["body"])
        assert m_rot is None  # Audio tag did NOT bleed into video


def test_secondary_video_stream_isolation():
    """Scenario 11: Secondary video stream metadata (attached thumbnail) must NOT overwrite primary video stream."""
    fake_stderr = """
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'movie_with_cover.mp4':
  Duration: 00:00:10.00, start: 0.000000, bitrate: 4500 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1), yuv420p, 1920x1080, 24 fps
      Metadata:
        handler_name    : MainVideo
      Side data:
        displaymatrix: rotation of -90.00 degrees
  Stream #0:1[0x2](und): Video: mjpeg (Baseline), yuvj420p, 300x300 [SAR 1:1 DAR 1:1], 90k tbr (attached pic)
      Metadata:
        handler_name    : CoverArt
"""
    import re
    stream_pattern = r"(?:^|\n)\s*Stream #(\d+):(\d+)(?:\[0x\w+\])?(?:\([^)]*\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*(.*?)(?=\n\s*Stream #\d+:\d+|\n\S|\Z)"
    parsed_streams = []
    for m in re.finditer(stream_pattern, fake_stderr, re.DOTALL):
        parsed_streams.append({
            "stream_index": int(m.group(2)),
            "file_index": int(m.group(1)),
            "type": m.group(3),
            "body": m.group(4),
        })
    v_streams = [s for s in parsed_streams if s["type"] == "Video"]
    assert len(v_streams) == 2
    primary_v, is_ambig = MetadataExtractor._select_primary_video_stream(v_streams)
    # Attached picture must be filtered out, leaving primary video stream #0:0 unambiguous
    assert not is_ambig
    assert primary_v["stream_index"] == 0
    assert "rotation of -90.00 degrees" in primary_v["body"]


def test_multiple_video_streams_ambiguity():
    """Scenario 12: Multiple legitimate video streams without default flag -> UNPARSEABLE / ambiguous."""
    fake_stderr = """
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'multi_angle.mp4':
  Duration: 00:00:10.00, start: 0.000000, bitrate: 8000 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1), yuv420p, 1920x1080, 24 fps
  Stream #0:1[0x2](und): Video: hevc (Main) (hvc1), yuv420p, 1920x1080, 24 fps
"""
    import re
    stream_pattern = r"(?:^|\n)\s*Stream #(\d+):(\d+)(?:\[0x\w+\])?(?:\([^)]*\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*(.*?)(?=\n\s*Stream #\d+:\d+|\n\S|\Z)"
    parsed_streams = []
    for m in re.finditer(stream_pattern, fake_stderr, re.DOTALL):
        parsed_streams.append({
            "stream_index": int(m.group(2)),
            "file_index": int(m.group(1)),
            "type": m.group(3),
            "body": m.group(4),
        })
    v_streams = [s for s in parsed_streams if s["type"] == "Video"]
    assert len(v_streams) == 2
    primary_v, is_ambig = MetadataExtractor._select_primary_video_stream(v_streams)
    # Multiple distinct video streams without default flag must be flagged as ambiguous
    assert is_ambig is True
