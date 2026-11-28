"""Comprehensive test suite for Phase 3.1: Rotation Sign & Double-Rotation Correction."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage
from storage.database import DatabaseManager
from storage.models import Job, JobStatus, RotationConfidence
from core.settings import SettingsManager
from core.metadata_extractor import MetadataExtractor, MediaMetadata
from core.rotation_engine import RotationEngine, RotationResult, ProcessingCleanupReport
from core.pipeline_worker import PipelineWorker
from ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def compute_file_sha256(filepath: str) -> str:
    """Computes whole-file SHA-256 hash."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def rotation_test_env():
    """Sets up a complete isolated test environment with synthetic test videos."""
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "rot_test.db")
        cfg_path = os.path.join(td, "rot_settings.json")
        ws_dir = os.path.join(td, "external_workspace")
        os.makedirs(ws_dir, exist_ok=True)

        db = DatabaseManager(db_path)
        settings_mgr = SettingsManager(cfg_path)
        settings_mgr.settings.workspace_directory = ws_dir
        settings_mgr.save_settings()

        # 1. Unrotated MP4 (0° / missing rotation)
        unrotated_mp4 = os.path.join(td, "unrotated.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=640x360:rate=24",
            "-f", "lavfi", "-i", "sine=duration=1:frequency=440",
            "-c:v", "libx264", "-c:a", "aac",
            unrotated_mp4
        ], capture_output=True, check=True)

        # 2. 90° CCW MP4 (already Rotate Left)
        rot90_mp4 = os.path.join(td, "rot90.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-display_rotation:v:0", "90",
            "-i", unrotated_mp4,
            "-c", "copy",
            rot90_mp4
        ], capture_output=True, check=True)

        # 3. 180° MP4
        rot180_mp4 = os.path.join(td, "rot180.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-display_rotation:v:0", "180",
            "-i", unrotated_mp4,
            "-c", "copy",
            rot180_mp4
        ], capture_output=True, check=True)

        # 4. 270° MP4 (90° CW / Rotate Right)
        rot270_mp4 = os.path.join(td, "rot270.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-display_rotation:v:0", "270",
            "-i", unrotated_mp4,
            "-c", "copy",
            rot270_mp4
        ], capture_output=True, check=True)

        # 5. Unrotated MOV (QuickTime Container)
        unrotated_mov = os.path.join(td, "unrotated.mov")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=30",
            "-f", "lavfi", "-i", "sine=duration=1:frequency=880",
            "-c:v", "libx264", "-c:a", "aac",
            unrotated_mov
        ], capture_output=True, check=True)

        # 6. Silent MP4 (Video Only, No Audio Stream)
        silent_mp4 = os.path.join(td, "silent.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=25",
            "-c:v", "libx264",
            silent_mp4
        ], capture_output=True, check=True)

        # 7. Multi-Stream MP4 (1 Video + 2 Audio Streams)
        multi_stream_mp4 = os.path.join(td, "multistream.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=640x360:rate=24",
            "-f", "lavfi", "-i", "sine=duration=1:frequency=440",
            "-f", "lavfi", "-i", "sine=duration=1:frequency=880",
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-c:v", "libx264", "-c:a", "aac",
            multi_stream_mp4
        ], capture_output=True, check=True)

        yield {
            "td": td,
            "db": db,
            "settings_mgr": settings_mgr,
            "ws_dir": ws_dir,
            "unrotated_mp4": unrotated_mp4,
            "rot90_mp4": rot90_mp4,
            "rot180_mp4": rot180_mp4,
            "rot270_mp4": rot270_mp4,
            "unrotated_mov": unrotated_mov,
            "silent_mp4": silent_mp4,
            "multi_stream_mp4": multi_stream_mp4,
        }


def test_calculate_target_rotation_rules():
    """
    Verifies rotation target calculation for all 4 initial rotation states
    following verified FFmpeg -display_rotation behavior:
    - 0° or None -> target: 90° (Rotate Left 90° CCW)
    - 90° -> skip with status 'already_rotated'
    - 180° -> target: 270° (180° + 90° CCW = 270°)
    - 270° -> target: 0° (270° CW + 90° CCW = 0°)
    """
    # 1. Unrotated (None or 0) -> target 90 (Rotate Left 90° CCW)
    m_unrot = MediaMetadata(is_valid_video=True, existing_rotation=None, rotation_confidence=RotationConfidence.MISSING)
    angle, err = RotationEngine.calculate_target_rotation(m_unrot)
    assert angle == 90
    assert err is None

    m_zero = MediaMetadata(is_valid_video=True, existing_rotation=0, rotation_confidence=RotationConfidence.CONFIRMED_ZERO)
    angle, err = RotationEngine.calculate_target_rotation(m_zero)
    assert angle == 90
    assert err is None

    # 2. 90° CCW -> already Rotate Left; must prevent double-rotation
    m_90 = MediaMetadata(is_valid_video=True, existing_rotation=90, rotation_confidence=RotationConfidence.CONFIRMED_ROTATION)
    angle, err = RotationEngine.calculate_target_rotation(m_90)
    assert angle is None
    assert err == "already_rotated"

    # 3. 180° -> rotating 90° CCW brings it to 270°
    m_180 = MediaMetadata(is_valid_video=True, existing_rotation=180, rotation_confidence=RotationConfidence.CONFIRMED_ROTATION)
    angle, err = RotationEngine.calculate_target_rotation(m_180)
    assert angle == 270
    assert err is None

    # 4. 270° (90° CW) -> rotating 90° CCW brings it to 0° (upright)
    m_270 = MediaMetadata(is_valid_video=True, existing_rotation=270, rotation_confidence=RotationConfidence.CONFIRMED_ROTATION)
    angle, err = RotationEngine.calculate_target_rotation(m_270)
    assert angle == 0
    assert err is None

    # 5. Conflicting or unsupported metadata -> conservative rejection (needs review)
    m_conf = MediaMetadata(is_valid_video=True, rotation_confidence=RotationConfidence.CONFLICTING, error_message="Conflict")
    angle, err = RotationEngine.calculate_target_rotation(m_conf)
    assert angle is None
    assert "conflicting" in err.lower()

    m_ambig = MediaMetadata(is_valid_video=True, is_ambiguous_primary_video=True)
    angle, err = RotationEngine.calculate_target_rotation(m_ambig)
    assert angle is None
    assert "ambiguous" in err.lower()


def test_visual_arrow_rotation_matches_physical_transpose_2():
    """
    Empirical visual verification:
    1. Render a synthetic video containing a clearly asymmetric white arrow pointing UP on a black background.
    2. Process it through RotationEngine.rotate_video() (Rotate Left 90° CCW).
    3. Compare the decoded output against FFmpeg's reference physical filter 'transpose=2' (90CounterClockwise).
    4. Verify pixel difference is ZERO (100% exact match).
    5. Verify arrowhead points LEFT (Rotate Left).
    6. Contrast with 'transpose=1' (Rotate Right) to prove it is NOT rotating right.
    """
    with tempfile.TemporaryDirectory() as td:
        arrow_src = os.path.join(td, "arrow_up.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=200x200:d=1",
            "-vf", "drawbox=x=95:y=60:w=10:h=120:color=white@1.0:t=fill,"
                   "drawbox=x=70:y=80:w=60:h=10:color=white@1.0:t=fill,"
                   "drawbox=x=80:y=70:w=40:h=10:color=white@1.0:t=fill,"
                   "drawbox=x=90:y=60:w=20:h=10:color=white@1.0:t=fill",
            "-c:v", "libx264", arrow_src
        ], check=True, capture_output=True)

        ws_dir = os.path.join(td, "workspace")
        staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
        os.makedirs(staged_dir, exist_ok=True)
        staged_path = os.path.join(staged_dir, "arrow_up.mp4")
        shutil.copy2(arrow_src, staged_path)

        job = Job(
            id=1001,
            original_filename="arrow_up.mp4",
            source_path=arrow_src,
            file_size=os.path.getsize(arrow_src),
            file_extension=".mp4",
            staged_path=staged_path,
            status=JobStatus.STAGED
        )

        # Run RotateFlow rotation
        result: RotationResult = RotationEngine.rotate_video(job, ws_dir)
        assert result.success is True
        assert result.rotation_applied == 90

        # Extract decoded frame from RotateFlow output (decoder automatically applies displaymatrix)
        frame_rot = os.path.join(td, "frame_rot.png")
        subprocess.run(["ffmpeg", "-y", "-i", result.processed_path, "-frames:v", "1", frame_rot], check=True, capture_output=True)

        # Extract reference frames using physical transpose filters
        frame_ref_ccw = os.path.join(td, "frame_ref_ccw.png")
        subprocess.run(["ffmpeg", "-y", "-i", arrow_src, "-vf", "transpose=2", "-frames:v", "1", frame_ref_ccw], check=True, capture_output=True)

        frame_ref_cw = os.path.join(td, "frame_ref_cw.png")
        subprocess.run(["ffmpeg", "-y", "-i", arrow_src, "-vf", "transpose=1", "-frames:v", "1", frame_ref_cw], check=True, capture_output=True)

        img_rot = QImage(frame_rot)
        img_ccw = QImage(frame_ref_ccw)
        img_cw = QImage(frame_ref_cw)

        # Compare pixel differences
        diff_ccw = 0
        diff_cw = 0
        for x in range(img_rot.width()):
            for y in range(img_rot.height()):
                if img_rot.pixelColor(x, y) != img_ccw.pixelColor(x, y):
                    diff_ccw += 1
                if img_rot.pixelColor(x, y) != img_cw.pixelColor(x, y):
                    diff_cw += 1

        # Must exactly match transpose=2 (0 pixel difference)
        assert diff_ccw == 0, f"Expected 0 diff with transpose=2, got {diff_ccw}"
        # Must differ significantly from transpose=1 (proof it is NOT rotating right)
        assert diff_cw > 0, "Rotated image must not match transpose=1 (Rotate Right)"

        # Inspect directional coordinates: verify arrowhead is on the LEFT
        white_pts = []
        for x in range(img_rot.width()):
            for y in range(img_rot.height()):
                if img_rot.pixelColor(x, y).red() > 150:
                    white_pts.append((x, y))

        min_x = min(p[0] for p in white_pts)
        max_x = max(p[0] for p in white_pts)
        left_density = sum(1 for p in white_pts if p[0] < min_x + 20)
        right_density = sum(1 for p in white_pts if p[0] > max_x - 20)
        assert left_density > right_density * 2, "Arrowhead must be on the left (Rotate Left)"


def test_visual_asymmetric_L_shape_rotation():
    """
    Empirical visual verification:
    Canvas 400x200 with an 'L' shape (tall vertical bar on the left edge).
    When rotated 90° CCW (Rotate Left):
    The tall bar on the left moves to the bottom edge.
    """
    with tempfile.TemporaryDirectory() as td:
        shape_src = os.path.join(td, "shape_L.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=400x200:d=1",
            "-vf", "drawbox=x=20:y=20:w=20:h=160:color=white@1.0:t=fill,"
                   "drawbox=x=20:y=160:w=120:h=20:color=white@1.0:t=fill",
            "-c:v", "libx264", shape_src
        ], check=True, capture_output=True)

        ws_dir = os.path.join(td, "workspace")
        staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
        os.makedirs(staged_dir, exist_ok=True)
        staged_path = os.path.join(staged_dir, "shape_L.mp4")
        shutil.copy2(shape_src, staged_path)

        job = Job(
            id=1002,
            original_filename="shape_L.mp4",
            source_path=shape_src,
            file_size=os.path.getsize(shape_src),
            file_extension=".mp4",
            staged_path=staged_path,
            status=JobStatus.STAGED
        )

        result = RotationEngine.rotate_video(job, ws_dir)
        assert result.success is True

        frame_out = os.path.join(td, "frame_L.png")
        subprocess.run(["ffmpeg", "-y", "-i", result.processed_path, "-frames:v", "1", frame_out], check=True, capture_output=True)
        img = QImage(frame_out)

        # Output canvas must be 200 wide x 400 high
        assert img.width() == 200
        assert img.height() == 400

        # In CCW rotation, the long bar (length 160) must be along the bottom horizontal edge
        white_pts = [
            (x, y) for x in range(img.width()) for y in range(img.height())
            if img.pixelColor(x, y).red() > 150
        ]
        min_y = min(p[1] for p in white_pts)
        max_y = max(p[1] for p in white_pts)
        bot_density = sum(1 for p in white_pts if p[1] > max_y - 30)
        top_density = sum(1 for p in white_pts if p[1] < min_y + 30)
        assert bot_density > top_density * 2, "Long bar must be at the bottom (Rotate Left / CCW)"


def test_four_initial_rotation_conditions(rotation_test_env):
    """
    Explicitly tests all 4 rotation states:
    1. 0° / unrotated -> targets 90° (Rotate Left 90° CCW)
    2. 90° -> skip with status 'already_rotated' (Double-rotation prevention)
    3. 180° -> targets 270° (180° + 90° CCW = 270°)
    4. 270° (90° CW) -> targets 0° (270° CW + 90° CCW = 0° upright)
    """
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)

    # Condition 1: 0° / unrotated MP4 -> targets 90°
    p_unrot = os.path.join(staged_dir, "cond1_unrot.mp4")
    shutil.copy2(env["unrotated_mp4"], p_unrot)
    job1 = Job(id=11, original_filename="cond1_unrot.mp4", source_path=env["unrotated_mp4"],
               file_size=os.path.getsize(p_unrot), file_extension=".mp4", staged_path=p_unrot, status=JobStatus.STAGED)
    res1 = RotationEngine.rotate_video(job1, ws_dir)
    assert res1.success is True
    assert res1.rotation_applied == 90
    m1 = MetadataExtractor.extract_metadata(res1.processed_path)
    assert m1.existing_rotation == 90

    # Condition 2: 90° MP4 -> skip with status 'already_rotated'
    p_90 = os.path.join(staged_dir, "cond2_rot90.mp4")
    shutil.copy2(env["rot90_mp4"], p_90)
    job2 = Job(id=12, original_filename="cond2_rot90.mp4", source_path=env["rot90_mp4"],
               file_size=os.path.getsize(p_90), file_extension=".mp4", staged_path=p_90, status=JobStatus.STAGED)
    res2 = RotationEngine.rotate_video(job2, ws_dir)
    assert res2.success is True
    assert res2.rotation_applied is None
    assert res2.skipped_reason is not None
    assert "already rotated" in res2.skipped_reason.lower()
    assert res2.processed_path == p_90

    # Condition 3: 180° MP4 -> targets 270°
    p_180 = os.path.join(staged_dir, "cond3_rot180.mp4")
    shutil.copy2(env["rot180_mp4"], p_180)
    job3 = Job(id=13, original_filename="cond3_rot180.mp4", source_path=env["rot180_mp4"],
               file_size=os.path.getsize(p_180), file_extension=".mp4", staged_path=p_180, status=JobStatus.STAGED)
    res3 = RotationEngine.rotate_video(job3, ws_dir)
    assert res3.success is True
    assert res3.rotation_applied == 270
    m3 = MetadataExtractor.extract_metadata(res3.processed_path)
    assert m3.existing_rotation == 270

    # Condition 4: 270° MP4 (90° CW) -> targets 0°
    p_270 = os.path.join(staged_dir, "cond4_rot270.mp4")
    shutil.copy2(env["rot270_mp4"], p_270)
    job4 = Job(id=14, original_filename="cond4_rot270.mp4", source_path=env["rot270_mp4"],
               file_size=os.path.getsize(p_270), file_extension=".mp4", staged_path=p_270, status=JobStatus.STAGED)
    res4 = RotationEngine.rotate_video(job4, ws_dir)
    assert res4.success is True
    assert res4.rotation_applied == 0
    m4 = MetadataExtractor.extract_metadata(res4.processed_path)
    assert m4.existing_rotation in (0, None)


def test_lossless_rotation_unrotated_mp4(rotation_test_env):
    """
    Test Unrotated MP4 video is rotated 90° CCW losslessly.
    Verifies:
    - Target rotation 90° is applied via display matrix.
    - Zero re-encoding: video packet SHA-256 before == after.
    - Audio packet SHA-256 before == after.
    - Source and staged files remain intact.
    """
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["unrotated_mp4"]
    src_hash = compute_file_sha256(src)

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "unrotated.mp4")
    shutil.copy2(src, staged_path)
    staged_hash = compute_file_sha256(staged_path)

    job = Job(
        id=1,
        original_filename="unrotated.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=staged_path,
        source_hash=src_hash,
        staged_hash=staged_hash,
        status=JobStatus.STAGED
    )

    result: RotationResult = RotationEngine.rotate_video(job, ws_dir)

    assert result.success is True
    assert result.rotation_applied == 90
    assert result.processed_path is not None
    assert os.path.isfile(result.processed_path)
    assert result.skipped_reason is None

    # Stream copy bit-for-bit mathematical proof
    assert result.video_stream_hash_before is not None
    assert result.video_stream_hash_after is not None
    assert result.video_stream_hash_before == result.video_stream_hash_after

    assert result.audio_stream_hash_before is not None
    assert result.audio_stream_hash_after is not None
    assert result.audio_stream_hash_before == result.audio_stream_hash_after

    # Verify output metadata
    out_meta = MetadataExtractor.extract_metadata(result.processed_path)
    assert out_meta.is_valid_video is True
    assert out_meta.existing_rotation == 90
    assert out_meta.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION

    # Source & staged immutability
    assert compute_file_sha256(src) == src_hash
    assert compute_file_sha256(staged_path) == staged_hash


def test_lossless_rotation_mov(rotation_test_env):
    """QuickTime MOV container is rotated losslessly with bit-exact packets."""
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["unrotated_mov"]

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "unrotated.mov")
    shutil.copy2(src, staged_path)

    job = Job(
        id=2,
        original_filename="unrotated.mov",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mov",
        staged_path=staged_path,
        status=JobStatus.STAGED
    )

    result = RotationEngine.rotate_video(job, ws_dir)

    assert result.success is True
    assert result.rotation_applied == 90
    assert result.video_stream_hash_before == result.video_stream_hash_after
    assert result.audio_stream_hash_before == result.audio_stream_hash_after

    out_meta = MetadataExtractor.extract_metadata(result.processed_path)
    assert out_meta.existing_rotation == 90


def test_double_rotation_prevention_on_rerun(rotation_test_env):
    """
    Idempotency test: Re-running a completed processed output through
    the rotation engine detects it is already 90° and avoids double rotation.
    """
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["unrotated_mp4"]

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "rerun_unrot.mp4")
    shutil.copy2(src, staged_path)

    job1 = Job(
        id=61,
        original_filename="rerun_unrot.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=staged_path,
        status=JobStatus.STAGED
    )

    # First pass: rotated to 90°
    res1 = RotationEngine.rotate_video(job1, ws_dir)
    assert res1.success is True
    assert res1.rotation_applied == 90

    # Second pass: pass output video as a new staged job
    job2 = Job(
        id=62,
        original_filename="rerun_processed.mp4",
        source_path=src,
        file_size=os.path.getsize(res1.processed_path),
        file_extension=".mp4",
        staged_path=res1.processed_path,
        status=JobStatus.STAGED
    )

    res2 = RotationEngine.rotate_video(job2, ws_dir)
    assert res2.success is True
    assert res2.rotation_applied is None
    assert res2.skipped_reason is not None
    assert "already rotated" in res2.skipped_reason.lower()


def test_silent_video_lossless_rotation(rotation_test_env):
    """Silent video (no audio stream) is rotated losslessly."""
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["silent_mp4"]

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "silent.mp4")
    shutil.copy2(src, staged_path)

    job = Job(
        id=7,
        original_filename="silent.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=staged_path,
        status=JobStatus.STAGED
    )

    result = RotationEngine.rotate_video(job, ws_dir)

    assert result.success is True
    assert result.rotation_applied == 90
    assert result.video_stream_hash_before == result.video_stream_hash_after
    assert result.audio_stream_hash_before is None
    assert result.audio_stream_hash_after is None

    out_meta = MetadataExtractor.extract_metadata(result.processed_path)
    assert out_meta.has_audio is False
    assert out_meta.existing_rotation == 90


def test_multistream_preservation(rotation_test_env):
    """Video with 1 video and 2 audio streams preserves all streams (-map 0)."""
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["multi_stream_mp4"]

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "multistream.mp4")
    shutil.copy2(src, staged_path)

    job = Job(
        id=8,
        original_filename="multistream.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=staged_path,
        status=JobStatus.STAGED
    )

    result = RotationEngine.rotate_video(job, ws_dir)

    assert result.success is True
    assert result.rotation_applied == 90
    assert result.video_stream_hash_before == result.video_stream_hash_after

    out_meta = MetadataExtractor.extract_metadata(result.processed_path)
    assert out_meta.total_video_streams == 1
    assert out_meta.audio_stream_count == 2
    assert out_meta.existing_rotation == 90


def test_conflicting_or_unsupported_metadata_rejected(rotation_test_env):
    """Files with conflicting or unparseable metadata are rejected from automatic rotation."""
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["unrotated_mp4"]

    job = Job(
        id=9,
        original_filename="conflict.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=src,
        status=JobStatus.STAGED
    )

    meta_conflict = MediaMetadata(
        is_valid_video=True,
        rotation_confidence=RotationConfidence.CONFLICTING,
        error_message="Conflicting display matrix and legacy tag"
    )

    result = RotationEngine.rotate_video(job, ws_dir, meta=meta_conflict)
    assert result.success is False
    assert "manual review" in result.error_message.lower()

    proc_dir = RotationEngine.get_processed_directory(ws_dir)
    if os.path.isdir(proc_dir):
        tmp_files = [f for f in os.listdir(proc_dir) if f.startswith(".processing.")]
        assert len(tmp_files) == 0


def test_collision_resistant_output_naming(rotation_test_env):
    """Existing processed output files are never overwritten."""
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["unrotated_mp4"]

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "collision_test.mp4")
    shutil.copy2(src, staged_path)

    job1 = Job(
        id=101,
        original_filename="collision_test.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=staged_path,
        status=JobStatus.STAGED
    )

    res1 = RotationEngine.rotate_video(job1, ws_dir)
    assert res1.success is True
    p1 = res1.processed_path

    job2 = Job(
        id=102,
        original_filename="collision_test.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=staged_path,
        status=JobStatus.STAGED
    )

    res2 = RotationEngine.rotate_video(job2, ws_dir)
    assert res2.success is True
    p2 = res2.processed_path

    assert p1 != p2
    assert os.path.isfile(p1)
    assert os.path.isfile(p2)
    assert "_1.mp4" in os.path.basename(p2)


def test_atomic_rename_and_orphaned_cleanup(rotation_test_env):
    """Stale processing temp files are safely detected and cleaned up."""
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    db: DatabaseManager = env["db"]

    proc_dir = RotationEngine.get_processed_directory(ws_dir)
    os.makedirs(proc_dir, exist_ok=True)

    abandoned_job = Job(
        original_filename="clip_interrupted.mp4",
        source_path="/fake/clip_interrupted.mp4",
        file_size=5000,
        file_extension=".mp4",
        status=JobStatus.ANALYZED
    )
    db.insert_job(abandoned_job)

    stale_tmp = os.path.join(proc_dir, "clip_interrupted.mp4.processing.0123456789abcdef0123456789abcdef.tmp")
    with open(stale_tmp, "wb") as f:
        f.write(b"partial video data")

    valid_file = os.path.join(proc_dir, "legitimate_video.mp4")
    with open(valid_file, "wb") as f:
        f.write(b"legitimate output")

    other_file = os.path.join(proc_dir, "notes.txt")
    with open(other_file, "w") as f:
        f.write("text file")

    report: ProcessingCleanupReport = RotationEngine.cleanup_orphaned_processing_files(ws_dir, db)

    assert report.scanned_count >= 1
    assert stale_tmp in report.removed_files
    assert not os.path.exists(stale_tmp)
    assert os.path.exists(valid_file)
    assert os.path.exists(other_file)


def test_pipeline_worker_rotation_integration(rotation_test_env):
    """PipelineWorker end-to-end integration with enable_rotation=True."""
    env = rotation_test_env
    db: DatabaseManager = env["db"]
    ws_dir = env["ws_dir"]
    src = env["unrotated_mp4"]

    db.clear_all_jobs()
    job = Job(
        original_filename="worker_rot.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        status=JobStatus.READY
    )
    db.insert_job(job)

    worker = PipelineWorker(db, ws_dir, enable_rotation=True)
    worker.run()

    retrieved = db.get_job_by_id(job.id)
    assert retrieved is not None
    assert retrieved.status == JobStatus.COMPLETED
    # Direct processing without staging: staged_path is None (zero staging files created)
    assert retrieved.staged_path is None
    assert retrieved.processed_path is not None
    assert retrieved.rotation_applied == 90
    assert retrieved.video_stream_hash_before == retrieved.video_stream_hash_after
    assert retrieved.audio_stream_hash_before == retrieved.audio_stream_hash_after
    assert os.path.isfile(retrieved.processed_path)
    assert os.path.isfile(src)  # Source file remains untouched
    # Staging directory must not have any files
    staging_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    assert not os.path.exists(staging_dir) or len(os.listdir(staging_dir)) == 0


def test_ui_rotate_button_action(qapp, rotation_test_env):
    """UI Rotate 90° CCW button initiates pipeline and updates queue."""
    env = rotation_test_env
    db: DatabaseManager = env["db"]
    settings_mgr: SettingsManager = env["settings_mgr"]
    src = env["unrotated_mp4"]

    db.clear_all_jobs()
    window = MainWindow(db, settings_mgr)

    window._on_files_dropped([src])
    assert window.queue_table.rowCount() == 1

    window._on_rotate_clicked()

    if window.worker:
        window.worker.wait(10000)
    qapp.processEvents()

    assert window.queue_table.rowCount() == 1
    col_status = window.queue_table.item(0, 6).text()
    assert "COMPLETED" in col_status
    assert "Completed: 1" in window.summary_label.text()

    jobs = db.get_all_jobs()
    assert len(jobs) == 1
    assert jobs[0].status == JobStatus.COMPLETED
    assert jobs[0].rotation_applied == 90


def test_real_camera_unrotated_footage_lossless_rotation(rotation_test_env):
    """
    Real camera footage (Apple iPhone 17 unrotated 1080p MOV) lossless rotation.
    Guarantees:
    - Original source is NEVER modified, moved, or deleted.
    - Lossless rotation applies 90° CCW.
    - Video packet stream SHA-256 before == after (Zero re-encoding proof).
    - Audio packet stream SHA-256 before == after.
    """
    real_sample_path = "/Users/filius/Downloads/IMG_0695.MOV"
    if not os.path.isfile(real_sample_path):
        pytest.skip(f"Real camera sample not present: {real_sample_path}")

    env = rotation_test_env
    ws_dir = env["ws_dir"]

    src_sha_before = compute_file_sha256(real_sample_path)
    src_size = os.path.getsize(real_sample_path)

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "IMG_0695.MOV")
    shutil.copy2(real_sample_path, staged_path)
    staged_sha_before = compute_file_sha256(staged_path)

    job = Job(
        id=999,
        original_filename="IMG_0695.MOV",
        source_path=real_sample_path,
        file_size=src_size,
        file_extension=".MOV",
        staged_path=staged_path,
        source_hash=src_sha_before,
        staged_hash=staged_sha_before,
        status=JobStatus.STAGED
    )

    res = RotationEngine.rotate_video(job, ws_dir)

    assert res.success is True
    assert res.rotation_applied == 90
    assert res.processed_path is not None
    assert os.path.isfile(res.processed_path)

    # 1. Packet stream SHA-256 match proof
    assert res.video_stream_hash_before is not None
    assert res.video_stream_hash_after is not None
    assert res.video_stream_hash_before == res.video_stream_hash_after

    assert res.audio_stream_hash_before is not None
    assert res.audio_stream_hash_after is not None
    assert res.audio_stream_hash_before == res.audio_stream_hash_after

    # 2. Source file immutability proof: absolutely zero modification
    src_sha_after = compute_file_sha256(real_sample_path)
    assert src_sha_before == src_sha_after
    assert os.path.getsize(real_sample_path) == src_size

    # 3. Output metadata check
    out_meta = MetadataExtractor.extract_metadata(res.processed_path)
    assert out_meta.is_valid_video is True
    assert out_meta.existing_rotation == 90


def test_real_camera_already_rotated_footage_skipped(rotation_test_env):
    """
    Real camera footage that already has 90° rotation (Nikon Z6 III DSC_2280.MP4)
    must be safely SKIPPED to prevent double rotation.
    """
    real_sample_path = "/Users/filius/SPECS/VIDEO/DSC_2280.MP4"
    if not os.path.isfile(real_sample_path):
        pytest.skip(f"Real camera sample not present: {real_sample_path}")

    env = rotation_test_env
    ws_dir = env["ws_dir"]

    src_sha_before = compute_file_sha256(real_sample_path)
    src_size = os.path.getsize(real_sample_path)

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "DSC_2280.MP4")
    shutil.copy2(real_sample_path, staged_path)
    staged_sha_before = compute_file_sha256(staged_path)

    job = Job(
        id=998,
        original_filename="DSC_2280.MP4",
        source_path=real_sample_path,
        file_size=src_size,
        file_extension=".MP4",
        staged_path=staged_path,
        source_hash=src_sha_before,
        staged_hash=staged_sha_before,
        status=JobStatus.STAGED
    )

    res = RotationEngine.rotate_video(job, ws_dir)

    assert res.success is True
    assert res.rotation_applied is None
    assert res.skipped_reason is not None
    assert "already rotated" in res.skipped_reason.lower()
    assert res.processed_path == staged_path

    # Immutability
    assert compute_file_sha256(real_sample_path) == src_sha_before


def test_sony_xavc_proprietary_data_stream_rotation(rotation_test_env):
    """
    Phase 4B.1.1: Sony XAVC S footage containing proprietary rtmd data streams
    must be rotated 90° CCW losslessly by excluding the un-muxable data track
    while preserving bit-exact video and pcm_s16be audio streams.
    """
    real_sample_path = "/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4"
    if not os.path.isfile(real_sample_path):
        pytest.skip(f"Sony camera sample not present on SD card: {real_sample_path}")

    env = rotation_test_env
    ws_dir = env["ws_dir"]

    src_sha_before = compute_file_sha256(real_sample_path)
    src_size = os.path.getsize(real_sample_path)

    staged_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    os.makedirs(staged_dir, exist_ok=True)
    staged_path = os.path.join(staged_dir, "C0001.MP4")
    shutil.copy2(real_sample_path, staged_path)
    staged_sha_before = compute_file_sha256(staged_path)

    # Verify input metadata before rotation
    in_meta = MetadataExtractor.extract_metadata(staged_path)
    assert in_meta.is_valid_video is True
    assert in_meta.width == 1920
    assert in_meta.height == 1080
    assert in_meta.has_audio is True
    assert in_meta.audio_codec == "pcm_s16be"
    assert in_meta.data_stream_count >= 1

    job = Job(
        id=999,
        original_filename="C0001.MP4",
        source_path=real_sample_path,
        file_size=src_size,
        file_extension=".MP4",
        staged_path=staged_path,
        source_hash=src_sha_before,
        staged_hash=staged_sha_before,
        status=JobStatus.STAGED
    )

    res = RotationEngine.rotate_video(job, ws_dir, meta=in_meta)

    assert res.success is True
    assert res.rotation_applied == 90
    assert res.warning_message is not None
    assert "Excluded" in res.warning_message
    assert len(res.excluded_data_streams) >= 1
    assert res.processed_path is not None
    assert os.path.isfile(res.processed_path)

    # Verify bit-exact packet streams
    assert res.video_stream_hash_before == res.video_stream_hash_after
    assert res.audio_stream_hash_before == res.audio_stream_hash_after

    # Verify output metadata
    out_meta = MetadataExtractor.extract_metadata(res.processed_path)
    assert out_meta.is_valid_video is True
    assert out_meta.width == 1920
    assert out_meta.height == 1080
    assert out_meta.existing_rotation == 90
    assert out_meta.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION
    assert out_meta.has_audio is True
    assert out_meta.audio_codec in ("pcm_s16be", "ipcm", "twos")

    # Verify source file immutability (SD card unchanged)
    assert compute_file_sha256(real_sample_path) == src_sha_before


def test_direct_source_rotation_without_staging(rotation_test_env):
    """
    Direct Mode: RotationEngine takes a Job with staged_path=None and reads
    directly from source_path, producing output into processed/ without any staging.
    """
    env = rotation_test_env
    ws_dir = env["ws_dir"]
    src = env["unrotated_mp4"]
    src_sha = compute_file_sha256(src)

    job = Job(
        id=777,
        original_filename="direct_unrot.mp4",
        source_path=src,
        file_size=os.path.getsize(src),
        file_extension=".mp4",
        staged_path=None,
        status=JobStatus.READY
    )

    res = RotationEngine.rotate_video(job, ws_dir)
    assert res.success is True
    assert res.rotation_applied == 90
    assert res.processed_path is not None
    assert os.path.isfile(res.processed_path)
    assert os.path.dirname(os.path.abspath(res.processed_path)) == os.path.abspath(
        os.path.join(ws_dir, "RotateFlow_Workspace", "processed")
    )
    # Bit-exact packet stream verification
    assert res.video_stream_hash_before == res.video_stream_hash_after
    assert res.audio_stream_hash_before == res.audio_stream_hash_after

    # Source file completely intact
    assert compute_file_sha256(src) == src_sha

    # No staging folder or file was created
    staging_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    assert not os.path.exists(staging_dir) or len(os.listdir(staging_dir)) == 0

