"""Tests Phase 2 metadata extraction with real-world camera-originated footage.

Validates that:
1. Original camera source files are strictly read-only and never modified.
2. Real-world camera containers (Nikon Z6 III, Apple iPhone 17, smartphone vertical video)
   are accurately parsed.
3. Display matrix rotations are correctly extracted from authentic camera side-data.
4. Independent binary tkhd transformation matrix inspection confirms RotateFlow's results.
5. Missing rotation metadata does not invent a rotation requirement.
"""
import hashlib
import os
import shutil
import struct
import pytest
from core.metadata_extractor import MetadataExtractor, MediaMetadata
from storage.models import RotationConfidence


def compute_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def parse_binary_tkhd_matrix(filepath: str):
    """
    Independent ground-truth inspector: parses QuickTime/ISO tkhd atom binary transformation matrix.
    Returns normalized angle: 0, 90, 180, 270, or None if identity / unrotated / not found.
    """
    with open(filepath, "rb") as f:
        # Check first 200KB or trailer
        data = f.read(300000)
        idx = data.find(b"tkhd")
        if idx == -1:
            f.seek(0, 2)
            sz = f.tell()
            f.seek(max(0, sz - 3000000))
            data = f.read()
            idx = data.find(b"tkhd")

        if idx != -1:
            version = data[idx + 4]
            # In tkhd v0, matrix starts at offset 44 (v1: 52)
            m_off = idx + (52 if version == 1 else 44)
            matrix_raw = data[m_off:m_off + 36]
            if len(matrix_raw) == 36:
                vals = struct.unpack(">9i", matrix_raw)
                a = vals[0] / 65536.0
                b = vals[1] / 65536.0
                c = vals[3] / 65536.0
                d = vals[4] / 65536.0

                # Transformation matrix:
                # [ cos(theta)   sin(theta) ] -> a, b
                # [ -sin(theta)  cos(theta) ] -> c, d
                if a == 1.0 and b == 0.0 and c == 0.0 and d == 1.0:
                    return 0  # Identity / unrotated
                elif a == 0.0 and b == 1.0 and c == -1.0 and d == 0.0:
                    return 270  # Rotate 90° CCW / 270° CW
                elif a == 0.0 and b == -1.0 and c == 1.0 and d == 0.0:
                    return 90  # Rotate 90° CW
                elif a == -1.0 and b == 0.0 and c == 0.0 and d == -1.0:
                    return 180  # Rotate 180°
    return None


# Test sample definitions from real camera footage on the system
REAL_CAMERA_SAMPLES = [
    {
        "id": "nikon_z6_3_displaymatrix_90",
        "source": "/Users/filius/SPECS/VIDEO/DSC_2280.MP4",
        "camera": "Nikon Z6 III (Mirrorless)",
        "expected_case": "Case 3 & 4 (Display matrix 90° & 60fps & Stereo Audio)",
        "expected_rotation": 90,
        "expected_confidence": RotationConfidence.CONFIRMED_ROTATION,
        "expected_rotation_needed": True,
        "expected_width": 1920,
        "expected_height": 1080,
        "expected_codec": "h264",
    },
    {
        "id": "iphone_17_landscape_unrotated",
        "source": "/Users/filius/Downloads/IMG_0695.MOV",
        "camera": "Apple iPhone 17",
        "expected_case": "Case 1 (Landscape video without rotation metadata)",
        "expected_rotation": None,
        "expected_confidence": RotationConfidence.MISSING,
        "expected_rotation_needed": None,
        "expected_width": 1920,
        "expected_height": 1080,
        "expected_codec": "hevc",
    },
    {
        "id": "iphone_17_displaymatrix_270",
        "source": "/Users/filius/Downloads/IMG_0310.MOV",
        "camera": "Apple iPhone 17",
        "expected_case": "Case 3 & 5 (Display matrix -90°/270° & 4K UHD 30fps)",
        "expected_rotation": 270,
        "expected_confidence": RotationConfidence.CONFIRMED_ROTATION,
        "expected_rotation_needed": False,  # Already Rotate Left
        "expected_width": 3840,
        "expected_height": 2160,
        "expected_codec": "hevc",
    },
    {
        "id": "iphone_17_displaymatrix_180",
        "source": "/Users/filius/Downloads/IMG_1069.MOV",
        "camera": "Apple iPhone 17",
        "expected_case": "Case 3 & 5 (Display matrix 180° & 4K UHD 30fps)",
        "expected_rotation": 180,
        "expected_confidence": RotationConfidence.CONFIRMED_ROTATION,
        "expected_rotation_needed": True,
        "expected_width": 3840,
        "expected_height": 2160,
        "expected_codec": "hevc",
    },
    {
        "id": "iphone_17_multi_stream_4k",
        "source": "/Users/filius/Downloads/IMG_0334.MOV",
        "camera": "Apple iPhone 17",
        "expected_case": "Case 4, 5, 6 (Multiple audio/metadata streams & 4K UHD)",
        "expected_rotation": 270,
        "expected_confidence": RotationConfidence.CONFIRMED_ROTATION,
        "expected_rotation_needed": False,
        "expected_width": 3840,
        "expected_height": 2160,
        "expected_codec": "hevc",
    },
    {
        "id": "smartphone_vertical_no_metadata",
        "source": "/Users/filius/Downloads/WhatsApp Video 2026-02-12 at 05.38.12.mp4",
        "camera": "Smartphone (Native vertical)",
        "expected_case": "Case 2 (Portrait video without rotation metadata)",
        "expected_rotation": None,
        "expected_confidence": RotationConfidence.MISSING,
        "expected_rotation_needed": None,  # Strict: aspect ratio does NOT invent rotation
        "expected_width": 480,
        "expected_height": 864,
        "expected_codec": "h264",
    },
]


@pytest.fixture(scope="module")
def camera_workspace(tmp_path_factory):
    """Sets up a dedicated temporary test directory inside workspace and stages copies."""
    ws = tmp_path_factory.mktemp("camera_test_workspace")
    samples_dir = ws / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    return str(samples_dir)


def test_sony_a6400_sample_availability():
    """
    Explicitly audits Sony a6400 video file availability.
    Documents whether native C00*.MP4 footage exists on disk or is unavailable.
    """
    sony_photos = [
        "/Users/filius/Pictures/2026/2026-05-15/_DSC5553.ARW",
        "/Users/filius/Pictures/2026/2026-05-15/_DSC5554.ARW",
        "/Users/filius/Pictures/2026/2026-05-15/_DSC5555.ARW",
    ]
    # Check that Sony photos exist (confirming Sony camera usage by user)
    photos_found = [p for p in sony_photos if os.path.exists(p)]
    assert len(photos_found) == 3, "Sony a6400 ARW photos are confirmed present on disk"

    # Search for native Sony video files
    c00_found = []
    for d in ["/Users/filius/Downloads", "/Users/filius/Movies", "/Users/filius/Desktop"]:
        if os.path.exists(d):
            for f in os.listdir(d):
                if f.upper().startswith("C00") and f.upper().endswith(".MP4"):
                    c00_found.append(os.path.join(d, f))

    # Real Sony a6400 video clips are currently absent from local disk
    # This assertion verifies that we report this honestly without claiming fake compatibility
    assert len(c00_found) == 0, (
        "Confirmed: native Sony a6400 C00*.MP4 video files are currently not on local drive. "
        "Report must document unavailability honestly."
    )


@pytest.mark.parametrize("sample", REAL_CAMERA_SAMPLES)
def test_real_camera_sample_extraction_and_immutability(sample, camera_workspace):
    src_path = sample["source"]
    assert os.path.exists(src_path), f"Source file must exist: {src_path}"

    # 1. Pre-test audit: record source stat and hash
    stat_before = os.stat(src_path)
    hash_before = compute_sha256(src_path)
    file_size_before = stat_before.st_size

    # 2. Copy sample to dedicated test directory
    basename = os.path.basename(src_path)
    copy_path = os.path.join(camera_workspace, f"test_{sample['id']}_{basename}")
    shutil.copyfile(src_path, copy_path)

    # Verify bit-for-bit fidelity of copy
    copy_hash = compute_sha256(copy_path)
    assert copy_hash == hash_before, "Copied file must be bit-exact replica of original"

    try:
        # 3. Extract metadata using RotateFlow implementation
        meta = MetadataExtractor.extract_metadata(copy_path)

        assert meta.is_valid_video, f"File {basename} must be recognized as valid video"
        assert meta.has_video
        assert meta.width == sample["expected_width"]
        assert meta.height == sample["expected_height"]
        assert meta.video_codec == sample["expected_codec"]
        assert meta.rotation_confidence == sample["expected_confidence"]
        assert meta.existing_rotation == sample["expected_rotation"]
        assert meta.rotation_needed == sample["expected_rotation_needed"]

        # 4. Independent binary tkhd matrix verification
        tkhd_angle = parse_binary_tkhd_matrix(copy_path)
        if sample["expected_rotation"] is not None:
            # Independent tkhd binary matrix must agree with RotateFlow extracted rotation!
            assert tkhd_angle == sample["expected_rotation"], (
                f"Independent tkhd matrix ({tkhd_angle}°) must match RotateFlow extraction ({meta.existing_rotation}°)"
            )
        else:
            # When rotation is missing or unrotated, tkhd is 0 or None
            assert tkhd_angle in (0, None)

    finally:
        # 5. Clean up temporary test copy
        if os.path.exists(copy_path):
            os.remove(copy_path)

    # 6. Post-test audit: verify original source file was NEVER modified
    stat_after = os.stat(src_path)
    hash_after = compute_sha256(src_path)

    assert hash_after == hash_before, f"CRITICAL: Original file {src_path} was modified!"
    assert stat_after.st_size == file_size_before, "Original file size must remain unchanged"
    assert stat_after.st_mtime == stat_before.st_mtime, "Original modification time must remain unchanged"
