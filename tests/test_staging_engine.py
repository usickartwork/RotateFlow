"""Unit and integration tests for StagingEngine and atomic file copying."""
import hashlib
import os
import shutil
import tempfile
import pytest
from storage.models import Job, JobStatus
from core.staging_engine import StagingEngine, StagingResult, PreflightResult


def _sha256(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def test_single_file_staging():
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        src = os.path.join(td_src, "test_clip.mp4")
        with open(src, "wb") as f:
            f.write(b"SAMPLE_VIDEO_STREAM_BYTES_ABC_123" * 100)

        job = Job("test_clip.mp4", src, os.path.getsize(src), ".mp4")
        res = StagingEngine.stage_file(job, td_ws)

        assert res.success
        assert res.staged_path is not None
        assert os.path.exists(res.staged_path)
        assert res.source_hash == _sha256(src)
        assert res.staged_hash == _sha256(res.staged_path)
        assert res.source_hash == res.staged_hash


def test_multiple_file_staging():
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        jobs = []
        for i in range(3):
            src = os.path.join(td_src, f"clip_{i}.mp4")
            with open(src, "wb") as f:
                f.write(f"UNIQUE_PAYLOAD_{i}".encode("utf-8") * 500)
            jobs.append(Job(f"clip_{i}.mp4", src, os.path.getsize(src), ".mp4"))

        for j in jobs:
            res = StagingEngine.stage_file(j, td_ws)
            assert res.success
            assert os.path.exists(res.staged_path)
            assert res.source_hash == res.staged_hash


def test_large_file_streaming_copy():
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        src = os.path.join(td_src, "large_stream.mp4")
        # 4 MB synthetic stream
        chunk_data = b"STREAMING_CHUNK_1024_BYTES_DATA_" * 32  # 1 KB
        with open(src, "wb") as f:
            for _ in range(4096):
                f.write(chunk_data)

        job = Job("large_stream.mp4", src, os.path.getsize(src), ".mp4")
        progress_calls = []

        def _on_progress(curr, tot):
            progress_calls.append((curr, tot))

        res = StagingEngine.stage_file(job, td_ws, progress_cb=_on_progress)
        assert res.success
        assert len(progress_calls) >= 4  # Verified chunked progression
        assert progress_calls[-1][0] == progress_calls[-1][1]  # Final byte reached
        assert res.source_hash == _sha256(src)
        assert res.staged_hash == _sha256(res.staged_path)


def test_source_preservation_and_immutability():
    """Verify source files remain bit-exact and untouched."""
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        src = os.path.join(td_src, "camera_original.mp4")
        with open(src, "wb") as f:
            f.write(b"SACRED_CAMERA_BYTES_DO_NOT_ALTER")

        hash_before = _sha256(src)
        stat_before = os.stat(src)

        job = Job("camera_original.mp4", src, os.path.getsize(src), ".mp4")
        res = StagingEngine.stage_file(job, td_ws)
        assert res.success

        hash_after = _sha256(src)
        stat_after = os.stat(src)

        assert hash_before == hash_after
        assert stat_before.st_size == stat_after.st_size
        assert stat_before.st_mtime == stat_after.st_mtime


def test_source_modification_during_copying():
    """If source is modified during copying, staging must fail and clean up."""
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        src = os.path.join(td_src, "tampered.mp4")
        with open(src, "wb") as f:
            f.write(b"INITIAL_BYTES_ABC" * 1000)

        job = Job("tampered.mp4", src, os.path.getsize(src), ".mp4")
        has_tampered = False

        def _tamper_mid_copy(curr, tot):
            nonlocal has_tampered
            if not has_tampered:
                has_tampered = True
                with open(src, "ab") as f_append:
                    f_append.write(b"_APPENDED_CORRUPTION")

        res = StagingEngine.stage_file(job, td_ws, progress_cb=_tamper_mid_copy)
        assert not res.success
        assert "modified" in res.error_message.lower() or "integrity" in res.error_message.lower()

        # Temporary files must be cleaned up
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        if os.path.exists(staging_dir):
            files = os.listdir(staging_dir)
            assert not any(".tmp" in f for f in files)


def test_duplicate_destination_and_protection():
    """Staging must never overwrite an existing destination file."""
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        src1 = os.path.join(td_src, "video.mp4")
        with open(src1, "wb") as f:
            f.write(b"VIDEO_1_CONTENT")

        job1 = Job("video.mp4", src1, os.path.getsize(src1), ".mp4")
        res1 = StagingEngine.stage_file(job1, td_ws)
        assert res1.success
        staged_1 = res1.staged_path

        # Create a second distinct file with the identical original filename
        td_src2 = tempfile.mkdtemp()
        try:
            src2 = os.path.join(td_src2, "video.mp4")
            with open(src2, "wb") as f:
                f.write(b"VIDEO_2_DIFFERENT_CONTENT")

            job2 = Job("video.mp4", src2, os.path.getsize(src2), ".mp4")
            res2 = StagingEngine.stage_file(job2, td_ws)
            assert res2.success
            staged_2 = res2.staged_path

            # Staged paths must be distinct to prevent overwrite
            assert staged_1 != staged_2
            assert os.path.exists(staged_1)
            assert os.path.exists(staged_2)
            assert _sha256(staged_1) == _sha256(src1)
            assert _sha256(staged_2) == _sha256(src2)
        finally:
            shutil.rmtree(td_src2)


def test_insufficient_external_storage_preflight(monkeypatch):
    """Storage preflight check must reject staging if capacity is insufficient."""
    with tempfile.TemporaryDirectory() as td_ws:
        job = Job("large.mp4", "/fake/path/large.mp4", 10 * 1024 * 1024 * 1024, ".mp4")  # 10 GB

        # Mock disk_usage to return only 5 GB free
        import collections
        usage_namedtuple = collections.namedtuple("usage", "total used free")
        monkeypatch.setattr(shutil, "disk_usage", lambda path: usage_namedtuple(100 * 1024**3, 95 * 1024**3, 5 * 1024**3))

        pre = StagingEngine.check_preflight([job], td_ws)
        assert not pre.is_sufficient
        assert "insufficient" in pre.error_message.lower()


def test_external_drive_disconnection_simulation():
    """Unmounted external drive path must fail safely without crashing."""
    job = Job("clip.mp4", "/tmp/does_not_matter.mp4", 1000, ".mp4")
    # Path on non-existent volume
    fake_ext_drive = "/Volumes/Simulated_Disconnected_SD_9999"
    pre = StagingEngine.check_preflight([job], fake_ext_drive)
    assert not pre.is_sufficient
    assert "not configured" in pre.error_message or "unmounted" in pre.error_message

    res = StagingEngine.stage_file(job, fake_ext_drive)
    assert not res.success


def test_cleanup_orphaned_staging_files_removes_stale_temp_files():
    """Scenario 13: Cleanup purges abandoned .staging.<32hex>.tmp files."""
    with tempfile.TemporaryDirectory() as td_ws:
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        os.makedirs(staging_dir, exist_ok=True)

        orphan_tmp = os.path.join(staging_dir, "clip_abandoned.mp4.staging.0123456789abcdef0123456789abcdef.tmp")
        with open(orphan_tmp, "wb") as f:
            f.write(b"STALE_ORPHANED_DATA")

        assert os.path.exists(orphan_tmp)

        report = StagingEngine.cleanup_orphaned_staging_files(td_ws)
        assert len(report.removed_files) == 1
        assert orphan_tmp in report.removed_files
        assert not os.path.exists(orphan_tmp)


def test_cleanup_preserves_active_staging_jobs():
    """Scenario 14: Active staging temporary files must not be removed."""
    from storage.database import DatabaseManager

    with tempfile.TemporaryDirectory() as td_ws, tempfile.TemporaryDirectory() as td_db:
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        os.makedirs(staging_dir, exist_ok=True)

        db_path = os.path.join(td_db, "test.db")
        db = DatabaseManager(db_path)

        active_job = Job("active_clip.mp4", "/fake/active_clip.mp4", 5000, ".mp4", status=JobStatus.STAGING)
        db.insert_job(active_job)

        active_tmp = os.path.join(staging_dir, "active_clip.mp4.staging.abcdef0123456789abcdef0123456789.tmp")
        with open(active_tmp, "wb") as f:
            f.write(b"IN_PROGRESS_STREAMING_BYTES")

        report = StagingEngine.cleanup_orphaned_staging_files(td_ws, db=db)
        assert len(report.removed_files) == 0
        assert len(report.retained_active_files) == 1
        assert active_tmp in report.retained_active_files
        assert os.path.exists(active_tmp)  # Still exists


def test_cleanup_preserves_unknown_and_non_matching_files():
    """Scenario 15: Unknown files (e.g. other.txt, non-matching temp) must not be removed."""
    with tempfile.TemporaryDirectory() as td_ws:
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        os.makedirs(staging_dir, exist_ok=True)

        unknown_txt = os.path.join(staging_dir, "user_notes.txt")
        non_matching_tmp = os.path.join(staging_dir, "random_cache.tmp")
        with open(unknown_txt, "w") as f:
            f.write("Important user note")
        with open(non_matching_tmp, "w") as f:
            f.write("Cache file")

        report = StagingEngine.cleanup_orphaned_staging_files(td_ws)
        assert len(report.removed_files) == 0
        assert len(report.ignored_unknown_files) == 2
        assert os.path.exists(unknown_txt)
        assert os.path.exists(non_matching_tmp)


def test_cleanup_preserves_completed_staged_videos():
    """Scenario 16: Existing completed staged files (*.mp4, *.mov) must remain untouched."""
    with tempfile.TemporaryDirectory() as td_ws:
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        os.makedirs(staging_dir, exist_ok=True)

        completed_mp4 = os.path.join(staging_dir, "completed_clip.mp4")
        completed_mov = os.path.join(staging_dir, "completed_clip.mov")
        with open(completed_mp4, "wb") as f:
            f.write(b"FINAL_COMPLETED_VIDEO_STREAM")
        with open(completed_mov, "wb") as f:
            f.write(b"FINAL_COMPLETED_MOV_STREAM")

        report = StagingEngine.cleanup_orphaned_staging_files(td_ws)
        assert len(report.removed_files) == 0
        assert os.path.exists(completed_mp4)
        assert os.path.exists(completed_mov)


def test_cleanup_staged_file_success():
    """Verify StagingEngine.cleanup_staged_file successfully deletes files inside staging dir."""
    with tempfile.TemporaryDirectory() as td_ws:
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        os.makedirs(staging_dir, exist_ok=True)

        staged_file = os.path.join(staging_dir, "clip_to_delete.mp4")
        with open(staged_file, "wb") as f:
            f.write(b"INTERMEDIATE_STAGED_PAYLOAD")

        assert os.path.exists(staged_file)
        success = StagingEngine.cleanup_staged_file(staged_file, td_ws)
        assert success is True
        assert not os.path.exists(staged_file)


def test_cleanup_staged_file_safety_boundaries():
    """Verify StagingEngine.cleanup_staged_file strictly refuses to delete files outside staging."""
    with tempfile.TemporaryDirectory() as td_src, tempfile.TemporaryDirectory() as td_ws:
        staging_dir = StagingEngine.get_staging_directory(td_ws)
        os.makedirs(staging_dir, exist_ok=True)

        # Source file (MUST NEVER BE DELETED)
        src_file = os.path.join(td_src, "source_original.mp4")
        with open(src_file, "wb") as f:
            f.write(b"ORIGINAL_CAMERA_FOOTAGE")

        # Processed file (MUST NEVER BE DELETED)
        proc_dir = os.path.join(td_ws, "RotateFlow_Workspace", "processed")
        os.makedirs(proc_dir, exist_ok=True)
        proc_file = os.path.join(proc_dir, "output.mp4")
        with open(proc_file, "wb") as f:
            f.write(b"ROTATED_OUTPUT_FOOTAGE")

        # 1. Attempt to cleanup source file
        assert StagingEngine.cleanup_staged_file(src_file, td_ws) is False
        assert os.path.exists(src_file)

        # 2. Attempt to cleanup processed file
        assert StagingEngine.cleanup_staged_file(proc_file, td_ws) is False
        assert os.path.exists(proc_file)

        # 3. Attempt to cleanup staging directory itself
        assert StagingEngine.cleanup_staged_file(staging_dir, td_ws) is False
        assert os.path.exists(staging_dir)

        # 4. Attempt to cleanup non-existent path
        assert StagingEngine.cleanup_staged_file(os.path.join(staging_dir, "ghost.mp4"), td_ws) is False

        # 5. Empty inputs
        assert StagingEngine.cleanup_staged_file("", td_ws) is False
        assert StagingEngine.cleanup_staged_file(None, td_ws) is False
        assert StagingEngine.cleanup_staged_file(src_file, "") is False

