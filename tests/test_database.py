"""Unit tests for SQLite database persistence in RotateFlow."""
import os
import tempfile
import pytest
from storage.database import DatabaseManager
from storage.models import Job, JobStatus


@pytest.fixture
def temp_db():
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "test_rotateflow.db")
        db = DatabaseManager(db_path)
        yield db, db_path


def test_database_initialization(temp_db):
    db, db_path = temp_db
    assert os.path.exists(db_path)
    jobs = db.get_all_jobs()
    assert len(jobs) == 0


def test_insert_and_retrieve_job(temp_db):
    db, _ = temp_db
    job = Job(
        original_filename="sample_clip.mp4",
        source_path="/Volumes/SD_CARD/DCIM/sample_clip.mp4",
        file_size=24500000,
        file_extension=".mp4",
        status=JobStatus.READY
    )
    inserted = db.insert_job(job)
    assert inserted.id is not None
    assert inserted.id > 0
    assert inserted.formatted_size == "23.4 MB"

    fetched = db.get_job_by_id(inserted.id)
    assert fetched is not None
    assert fetched.original_filename == "sample_clip.mp4"
    assert fetched.source_path == "/Volumes/SD_CARD/DCIM/sample_clip.mp4"
    assert fetched.status == JobStatus.READY


def test_duplicate_prevention(temp_db):
    db, _ = temp_db
    job1 = Job("clip1.mp4", "/Volumes/SD/clip1.mp4", 1000, ".mp4")
    db.insert_job(job1)

    assert db.exists_by_source_path("/Volumes/SD/clip1.mp4")
    assert not db.exists_by_source_path("/Volumes/SD/clip2.mp4")


def test_update_job_status(temp_db):
    db, _ = temp_db
    job = Job("clip1.mov", "/Volumes/SD/clip1.mov", 5000, ".mov")
    inserted = db.insert_job(job)

    success = db.update_job_status(inserted.id, JobStatus.PROCESSING)
    assert success
    updated = db.get_job_by_id(inserted.id)
    assert updated.status == JobStatus.PROCESSING


def test_clear_all_jobs(temp_db):
    db, _ = temp_db
    db.insert_job(Job("c1.mp4", "/path/c1.mp4", 100, ".mp4"))
    db.insert_job(Job("c2.mp4", "/path/c2.mp4", 200, ".mp4"))
    assert len(db.get_all_jobs()) == 2

    cleared = db.clear_all_jobs()
    assert cleared == 2
    assert len(db.get_all_jobs()) == 0


def test_queue_records_survive_application_restart(temp_db):
    db1, db_path = temp_db
    job1 = Job("session1.mp4", "/Volumes/Ext/session1.mp4", 50000000, ".mp4", JobStatus.READY)
    db1.insert_job(job1)

    # Simulate restart by instantiating a completely new DatabaseManager on the same path
    db2 = DatabaseManager(db_path)
    jobs = db2.get_all_jobs()
    assert len(jobs) == 1
    assert jobs[0].original_filename == "session1.mp4"
    assert jobs[0].status == JobStatus.READY
