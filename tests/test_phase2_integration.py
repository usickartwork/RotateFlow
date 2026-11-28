"""End-to-end integration tests for Phase 2 staging, analysis, recovery, and UI."""
import os
import subprocess
import tempfile
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from storage.database import DatabaseManager
from storage.models import Job, JobStatus, RotationConfidence
from core.settings import SettingsManager
from core.pipeline_worker import PipelineWorker
from ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def phase2_env():
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "p2_test.db")
        cfg_path = os.path.join(td, "p2_settings.json")
        ws_dir = os.path.join(td, "external_workspace")
        os.makedirs(ws_dir, exist_ok=True)

        db = DatabaseManager(db_path)
        settings_mgr = SettingsManager(cfg_path)
        settings_mgr.settings.workspace_directory = ws_dir
        settings_mgr.save_settings()

        # Generate 2 synthetic test clips
        src_a = os.path.join(td, "clip_alpha.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=640x360:rate=24",
            "-f", "lavfi", "-i", "sine=duration=1",
            "-c:v", "libx264", "-c:a", "aac",
            src_a
        ], capture_output=True, check=True)

        src_b = os.path.join(td, "clip_beta.mov")
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=30",
            "-c:v", "libx264",
            src_b
        ], capture_output=True, check=True)

        src_c = os.path.join(td, "clip_gamma.mp4")
        subprocess.run([
            "ffmpeg", "-y",
            "-display_rotation:v:0", "270",
            "-i", src_a,
            "-c", "copy",
            src_c
        ], capture_output=True, check=True)

        yield {
            "db": db,
            "db_path": db_path,
            "settings_mgr": settings_mgr,
            "ws_dir": ws_dir,
            "src_a": src_a,
            "src_b": src_b,
            "src_c": src_c,
            "td": td,
        }


def test_pipeline_worker_end_to_end(qapp, phase2_env):
    db: DatabaseManager = phase2_env["db"]
    ws_dir = phase2_env["ws_dir"]
    src_a = phase2_env["src_a"]
    src_b = phase2_env["src_b"]
    src_c = phase2_env["src_c"]

    job1 = Job("clip_alpha.mp4", src_a, os.path.getsize(src_a), ".mp4", JobStatus.READY)
    job2 = Job("clip_beta.mov", src_b, os.path.getsize(src_b), ".mov", JobStatus.READY)
    job3 = Job("clip_gamma.mp4", src_c, os.path.getsize(src_c), ".mp4", JobStatus.READY)
    db.insert_job(job1)
    db.insert_job(job2)
    db.insert_job(job3)

    updated_jobs = []
    finished_counts = []

    worker = PipelineWorker(db, ws_dir)
    worker.job_updated.connect(lambda j: updated_jobs.append(j))
    worker.batch_finished.connect(lambda s, f: finished_counts.append((s, f)))

    # Run synchronously for deterministic test
    worker.run()

    assert len(finished_counts) == 1
    assert finished_counts[0] == (3, 0)  # 3 succeeded, 0 failed

    # Inspect persistent DB records for job1 (missing metadata, unrotated)
    j1_db = db.get_job_by_id(job1.id)
    assert j1_db.status == JobStatus.ANALYZED
    assert j1_db.staged_path is not None
    assert os.path.exists(j1_db.staged_path)
    assert j1_db.source_hash == j1_db.staged_hash
    assert j1_db.resolution == "640x360"
    assert j1_db.video_codec in ("h264", "avc1")
    assert j1_db.audio_codec in ("aac", "mp4a")
    assert j1_db.rotation_confidence == RotationConfidence.MISSING
    assert j1_db.existing_rotation is None
    assert j1_db.rotation_needed is None  # Strict Phase 2.2: never silently assumes True or 0°

    # Inspect persistent DB records for job2 (silent)
    j2_db = db.get_job_by_id(job2.id)
    assert j2_db.status == JobStatus.ANALYZED
    assert j2_db.resolution == "320x240"
    assert j2_db.audio_codec is None  # Silent video
    assert j2_db.rotation_confidence == RotationConfidence.MISSING

    # Inspect persistent DB records for job3 (confirmed 270° rotation)
    j3_db = db.get_job_by_id(job3.id)
    assert j3_db.status == JobStatus.ANALYZED
    assert j3_db.rotation_confidence == RotationConfidence.CONFIRMED_ROTATION
    assert j3_db.existing_rotation == 270
    assert j3_db.rotation_needed is False  # Already Rotate Left, prevents double-rotation


def test_pipeline_worker_flags_needs_review_on_ambiguity_or_conflict(phase2_env, monkeypatch):
    """Scenario 17: Worker marks conflicting/unparseable/ambiguous streams as NEEDS_REVIEW."""
    from core.metadata_extractor import MetadataExtractor, MediaMetadata

    db: DatabaseManager = phase2_env["db"]
    ws_dir = phase2_env["ws_dir"]
    src_a = phase2_env["src_a"]

    job_conflict = Job("clip_conflict.mp4", src_a, os.path.getsize(src_a), ".mp4", JobStatus.READY)
    db.insert_job(job_conflict)

    def mock_extract(path):
        return MediaMetadata(
            has_video=True,
            is_valid_video=True,
            width=1920,
            height=1080,
            resolution="1920x1080",
            duration=2.0,
            video_codec="h264",
            display_matrix_rotation=90,
            metadata_tag_rotation=180,
            existing_rotation=90,
            rotation_source="conflicting",
            rotation_confidence=RotationConfidence.CONFLICTING,
            rotation_needed=False,
            error_message="Conflicting rotation metadata"
        )

    monkeypatch.setattr(MetadataExtractor, "extract_metadata", mock_extract)

    worker = PipelineWorker(db, ws_dir, job_ids=[job_conflict.id])
    worker.run()

    j_db = db.get_job_by_id(job_conflict.id)
    assert j_db.status == JobStatus.NEEDS_REVIEW
    assert j_db.rotation_confidence == RotationConfidence.CONFLICTING
    assert "conflicting" in j_db.error_message.lower()


def test_interrupted_staging_and_recovery(phase2_env):
    db: DatabaseManager = phase2_env["db"]
    src_a = phase2_env["src_a"]
    src_b = phase2_env["src_b"]

    # Insert a job stuck in STAGING (e.g. power loss or app killed)
    job_staged = Job("stuck.mp4", src_a, 1000, ".mp4", JobStatus.STAGING)
    db.insert_job(job_staged)

    # Insert a job stuck in ANALYZING with distinct source_path
    job_analyzing = Job("analyzing.mp4", src_b, 1000, ".mp4", JobStatus.ANALYZING)
    db.insert_job(job_analyzing)

    recovered = db.recover_interrupted_jobs()
    assert recovered == 2

    assert db.get_job_by_id(job_staged.id).status == JobStatus.PENDING
    assert db.get_job_by_id(job_analyzing.id).status == JobStatus.STAGED


def test_ui_stage_and_analyze_action(qapp, phase2_env):
    db: DatabaseManager = phase2_env["db"]
    settings_mgr = phase2_env["settings_mgr"]
    src_a = phase2_env["src_a"]

    db.clear_all_jobs()
    window = MainWindow(db, settings_mgr)

    # Drop file
    window._on_files_dropped([src_a])
    assert window.queue_table.rowCount() == 1

    # Trigger stage & analyze
    window._on_stage_and_analyze_clicked()

    # Wait for background worker to complete
    if window.worker:
        window.worker.wait(10000)
    qapp.processEvents()

    # Inspect table columns
    assert window.queue_table.rowCount() == 1
    col_res = window.queue_table.item(0, 2).text()
    col_codec = window.queue_table.item(0, 4).text()
    col_status = window.queue_table.item(0, 6).text()

    assert col_res == "640x360"
    assert "H264" in col_codec
    assert "ANALYZED" in col_status
    assert "Analyzed: 1" in window.summary_label.text()

    window.close()


def test_ui_drag_and_rotate_auto_cleanup_staging(qapp, phase2_env):
    """
    Option 1 verification:
    When user drops files and clicks rotate, the unrotated intermediate staging file
    is automatically cleaned up upon rotation success, leaving only the rotated file in processed/.
    Source file remains completely untouched.
    """
    import hashlib

    def _sha(p):
        h = hashlib.sha256()
        with open(p, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()

    db: DatabaseManager = phase2_env["db"]
    settings_mgr = phase2_env["settings_mgr"]
    src_a = phase2_env["src_a"]
    ws_dir = phase2_env["ws_dir"]

    src_hash_before = _sha(src_a)

    db.clear_all_jobs()
    window = MainWindow(db, settings_mgr)

    # 1. User drops file
    window._on_files_dropped([src_a])
    assert window.queue_table.rowCount() == 1

    # 2. User clicks rotate
    window._on_rotate_clicked()

    if window.worker:
        window.worker.wait(10000)
    qapp.processEvents()

    # 3. Verify status
    jobs = db.get_all_jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job.status == JobStatus.COMPLETED
    assert job.rotation_applied == 90

    # 4. Processed file exists in processed directory
    assert job.processed_path is not None
    assert os.path.isfile(job.processed_path)
    assert os.path.dirname(os.path.abspath(job.processed_path)) == os.path.abspath(
        os.path.join(ws_dir, "RotateFlow_Workspace", "processed")
    )

    # 5. Direct processing: zero staging files created (no intermediate unrotated files)
    assert job.staged_path is None or not os.path.exists(job.staged_path)
    staging_dir = os.path.join(ws_dir, "RotateFlow_Workspace", "staging")
    assert not os.path.exists(staging_dir) or len(os.listdir(staging_dir)) == 0

    # 6. Source file remains bit-exact and untouched
    assert _sha(src_a) == src_hash_before

    window.close()

