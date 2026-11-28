"""Automated Unit & Integration Tests for Google Photos Upload Engine (RotateFlow Phase 4B.2).

Ensures 100% mock-based testing with ZERO external network calls and ZERO modification
to source camera video files.
"""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch, PropertyMock

import requests
import pytest

from storage.database import DatabaseManager
from storage.models import Job, JobStatus, UploadRecord, UploadStatus
from core.settings import SettingsManager
from core.rotation_engine import RotationEngine
from core.auth_manager import GoogleAuthManager, AuthError
from core.upload_engine import (
    PreUploadValidator,
    GooglePhotosUploadClient,
    UploadError,
    UploadCancelledError,
    RateLimitExceededError,
    MediaItemCreationError,
)
from core.upload_worker import UploadWorker


class TestPreUploadValidator(unittest.TestCase):
    """Rigorous pre-upload validation and security checks."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.workspace_dir = os.path.join(self.temp_dir, "workspace")
        self.processed_dir = RotationEngine.get_processed_directory(self.workspace_dir)
        os.makedirs(self.processed_dir, exist_ok=True)

        # Create a valid synthetic processed video file
        self.test_file = os.path.join(self.processed_dir, "test_output.mp4")
        self.content = b"TEST_VIDEO_DATA_" * 1000
        with open(self.test_file, "wb") as f:
            f.write(self.content)

        self.file_hash = hashlib.sha256(self.content).hexdigest()

        self.valid_job = Job(
            id=1,
            original_filename="test_output.mp4",
            source_path="/Volumes/SD_CARD/DCIM/100MSDCF/test_output.mp4",
            file_size=len(self.content),
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            processed_path=self.test_file,
            processed_hash=self.file_hash,
        )

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_valid_job_passes(self):
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertTrue(is_valid)
        self.assertIsNone(reason)

    def test_non_completed_job_rejected(self):
        self.valid_job.status = JobStatus.ANALYZED
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("not in COMPLETED status", reason)

    def test_missing_processed_path_rejected(self):
        self.valid_job.processed_path = None
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("no processed output path", reason)

    def test_nonexistent_file_rejected(self):
        self.valid_job.processed_path = os.path.join(self.processed_dir, "nonexistent.mp4")
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("not found on disk", reason)

    def test_file_outside_workspace_rejected(self):
        outside_file = os.path.join(self.temp_dir, "outside.mp4")
        with open(outside_file, "wb") as f:
            f.write(self.content)

        self.valid_job.processed_path = outside_file
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("Security violation: output file", reason)

    def test_temporary_intermediate_file_rejected(self):
        temp_output = os.path.join(self.processed_dir, "video.tmp")
        with open(temp_output, "wb") as f:
            f.write(self.content)

        self.valid_job.processed_path = temp_output
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("Cannot upload temporary or intermediate file", reason)

    def test_empty_zero_byte_file_rejected(self):
        empty_file = os.path.join(self.processed_dir, "empty.mp4")
        with open(empty_file, "wb") as f:
            pass

        self.valid_job.processed_path = empty_file
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("empty (0 bytes)", reason)

    def test_tampered_hash_rejected(self):
        self.valid_job.processed_hash = "0000000000000000000000000000000000000000000000000000000000000000"
        is_valid, reason = PreUploadValidator.validate(self.valid_job, self.workspace_dir)
        self.assertFalse(is_valid)
        self.assertIn("Integrity check failed", reason)


class TestGooglePhotosUploadClient(unittest.TestCase):
    """Resumable upload client test suite with mocked network responses."""

    def setUp(self):
        self.auth_manager = MagicMock(spec=GoogleAuthManager)
        self.auth_manager.get_valid_access_token.return_value = "mock_access_token_xyz"
        self.session = MagicMock(spec=requests.Session)
        self.client = GooglePhotosUploadClient(
            auth_manager=self.auth_manager,
            chunk_size=1024 * 1024,  # 1 MB chunk for tests
            min_429_delay=0.01,       # fast backoff for tests
            session=self.session,
        )

    def test_start_resumable_session_success(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.headers = {
            "X-Goog-Upload-URL": "https://photoslibrary.googleapis.com/upload/session/12345",
            "X-Goog-Upload-Chunk-Granularity": "262144",
        }
        self.session.request.return_value = mock_resp

        url, granularity = self.client.start_resumable_session(
            filename="output.mp4",
            file_size=5000000,
        )

        self.assertEqual(url, "https://photoslibrary.googleapis.com/upload/session/12345")
        self.assertEqual(granularity, 262144)

        # Verify headers sent
        call_kwargs = self.session.request.call_args[1]
        headers = call_kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer mock_access_token_xyz")
        self.assertEqual(headers["X-Goog-Upload-Protocol"], "resumable")
        self.assertEqual(headers["X-Goog-Upload-Command"], "start")
        self.assertEqual(headers["X-Goog-Upload-Header-Content-Length"], "5000000")
        self.assertEqual(headers["X-Goog-Upload-File-Name"], "output.mp4")

    def test_start_resumable_session_missing_url_raises(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.headers = {}
        self.session.request.return_value = mock_resp

        with self.assertRaises(UploadError) as ctx:
            self.client.start_resumable_session("output.mp4", 1000)
        self.assertIn("did not return an X-Goog-Upload-URL", str(ctx.exception))

    def test_query_session_offset_success(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.headers = {"X-Goog-Upload-Size-Received": "2097152"}
        self.session.request.return_value = mock_resp

        offset = self.client.query_session_offset("https://session-url")
        self.assertEqual(offset, 2097152)

    def test_upload_chunks_single_chunk(self):
        temp_dir = tempfile.mkdtemp()
        file_path = os.path.join(temp_dir, "small_video.mp4")
        test_data = b"ABCDEFGHIJ" * 10  # 100 bytes
        with open(file_path, "wb") as f:
            f.write(test_data)

        try:
            mock_resp = MagicMock(spec=requests.Response)
            mock_resp.status_code = 200
            mock_resp.text = "mock_upload_token_final_999"
            self.session.request.return_value = mock_resp

            progress_calls = []

            token = self.client.upload_chunks(
                session_url="https://session-url",
                file_path=file_path,
                file_size=len(test_data),
                start_offset=0,
                progress_callback=lambda sent, total: progress_calls.append((sent, total)),
            )

            self.assertEqual(token, "mock_upload_token_final_999")
            self.assertEqual(len(progress_calls), 1)
            self.assertEqual(progress_calls[0], (100, 100))

            call_kwargs = self.session.request.call_args[1]
            self.assertEqual(call_kwargs["headers"]["X-Goog-Upload-Command"], "upload, finalize")
            self.assertEqual(call_kwargs["headers"]["X-Goog-Upload-Offset"], "0")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_upload_chunks_multi_chunk(self):
        temp_dir = tempfile.mkdtemp()
        file_path = os.path.join(temp_dir, "multi_chunk.mp4")
        # Client chunk size is 1 MB; create 2.5 MB file
        chunk_sz = self.client.chunk_size
        total_size = int(chunk_sz * 2.5)
        with open(file_path, "wb") as f:
            f.write(b"X" * total_size)

        try:
            resp1 = MagicMock(spec=requests.Response)
            resp1.status_code = 200
            resp1.text = ""

            resp2 = MagicMock(spec=requests.Response)
            resp2.status_code = 200
            resp2.text = ""

            resp3 = MagicMock(spec=requests.Response)
            resp3.status_code = 200
            resp3.text = "final_upload_token_multi"

            self.session.request.side_effect = [resp1, resp2, resp3]
            progress_calls = []

            token = self.client.upload_chunks(
                session_url="https://session-url",
                file_path=file_path,
                file_size=total_size,
                start_offset=0,
                progress_callback=lambda s, t: progress_calls.append(s),
            )

            self.assertEqual(token, "final_upload_token_multi")
            self.assertEqual(self.session.request.call_count, 3)
            # Third call should have finalize command
            final_call_headers = self.session.request.call_args_list[2][1]["headers"]
            self.assertEqual(final_call_headers["X-Goog-Upload-Command"], "upload, finalize")
            self.assertEqual(progress_calls, [chunk_sz, chunk_sz * 2, total_size])
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_http_401_triggers_token_refresh(self):
        resp_401 = MagicMock(spec=requests.Response)
        resp_401.status_code = 401
        resp_401.text = "Unauthorized token"

        resp_200 = MagicMock(spec=requests.Response)
        resp_200.status_code = 200
        resp_200.headers = {"X-Goog-Upload-URL": "https://new-url"}

        self.session.request.side_effect = [resp_401, resp_200]
        self.auth_manager.get_valid_access_token.side_effect = ["old_tok", "new_fresh_token"]

        url, _ = self.client.start_resumable_session("video.mp4", 1000)
        self.assertEqual(url, "https://new-url")
        self.assertEqual(self.session.request.call_count, 2)
        # Check retry had refreshed token
        second_call_headers = self.session.request.call_args_list[1][1]["headers"]
        self.assertEqual(second_call_headers["Authorization"], "Bearer new_fresh_token")

    def test_http_429_backoff_and_retry(self):
        resp_429 = MagicMock(spec=requests.Response)
        resp_429.status_code = 429
        resp_429.text = "Rate limit exceeded"

        resp_200 = MagicMock(spec=requests.Response)
        resp_200.status_code = 200
        resp_200.headers = {"X-Goog-Upload-URL": "https://retry-url"}

        self.session.request.side_effect = [resp_429, resp_200]

        with patch("time.sleep", return_value=None):
            url, _ = self.client.start_resumable_session("video.mp4", 1000)

        self.assertEqual(url, "https://retry-url")
        self.assertEqual(self.session.request.call_count, 2)

    def test_http_429_exhausts_retries_raises_rate_limit(self):
        resp_429 = MagicMock(spec=requests.Response)
        resp_429.status_code = 429
        resp_429.text = "Rate limit exceeded"

        self.session.request.return_value = resp_429

        with patch("time.sleep", return_value=None):
            with self.assertRaises(RateLimitExceededError):
                self.client.start_resumable_session("video.mp4", 1000)

    def test_cooperative_cancellation_during_upload(self):
        cancel_flag = [False]

        def cancel_checker():
            return cancel_flag[0]

        temp_dir = tempfile.mkdtemp()
        file_path = os.path.join(temp_dir, "cancel_test.mp4")
        with open(file_path, "wb") as f:
            f.write(b"DATA" * 100)

        try:
            cancel_flag[0] = True
            with self.assertRaises(UploadCancelledError):
                self.client.upload_chunks(
                    session_url="https://session",
                    file_path=file_path,
                    file_size=400,
                    cancel_check=cancel_checker,
                )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_batch_create_media_items_success(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "newMediaItemResults": [
                {
                    "uploadToken": "token_1",
                    "status": {"message": "Success"},
                    "mediaItem": {
                        "id": "MEDIA_ID_123",
                        "productUrl": "https://photos.google.com/item/123",
                    },
                }
            ]
        }
        self.session.request.return_value = mock_resp

        results = self.client.batch_create_media_items([
            {"fileName": "vid1.mp4", "uploadToken": "token_1"}
        ])

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["success"])
        self.assertEqual(results[0]["media_item_id"], "MEDIA_ID_123")
        self.assertEqual(results[0]["product_url"], "https://photos.google.com/item/123")

    def test_batch_create_media_items_partial_failure(self):
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "newMediaItemResults": [
                {
                    "uploadToken": "bad_token",
                    "status": {"code": 3, "message": "INVALID_ARGUMENT: Invalid upload token"},
                }
            ]
        }
        self.session.request.return_value = mock_resp

        results = self.client.batch_create_media_items([
            {"fileName": "bad.mp4", "uploadToken": "bad_token"}
        ])

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["success"])
        self.assertIn("INVALID_ARGUMENT", results[0]["status_message"])


class TestUploadWorkerAndDatabase(unittest.TestCase):
    """End-to-end integration tests between UploadWorker, DatabaseManager, and Mock Client."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test.db")
        self.db = DatabaseManager(self.db_path)
        self.workspace_dir = os.path.join(self.temp_dir, "workspace")
        self.processed_dir = RotationEngine.get_processed_directory(self.workspace_dir)
        os.makedirs(self.processed_dir, exist_ok=True)

        # Create source video (simulating SD card footage)
        self.sd_card_dir = os.path.join(self.temp_dir, "SD_CARD")
        os.makedirs(self.sd_card_dir, exist_ok=True)
        self.source_video = os.path.join(self.sd_card_dir, "C0001.MP4")
        self.source_content = b"CAMERA_FOOTAGE_ORIGINAL_" * 500
        with open(self.source_video, "wb") as f:
            f.write(self.source_content)
        self.source_hash_before = hashlib.sha256(self.source_content).hexdigest()

        # Create processed video in workspace
        self.processed_video = os.path.join(self.processed_dir, "C0001_rot90ccw.mp4")
        self.processed_content = b"ROTATED_VIDEO_DATA_" * 500
        with open(self.processed_video, "wb") as f:
            f.write(self.processed_content)
        self.processed_hash = hashlib.sha256(self.processed_content).hexdigest()

        # Insert job into SQLite
        self.job = Job(
            original_filename="C0001.MP4",
            source_path=self.source_video,
            file_size=len(self.processed_content),
            file_extension=".mp4",
            status=JobStatus.COMPLETED,
            processed_path=self.processed_video,
            processed_hash=self.processed_hash,
        )
        inserted = self.db.insert_job(self.job)
        self.job_id = inserted.id

        self.auth_manager = MagicMock(spec=GoogleAuthManager)
        self.auth_manager.get_valid_access_token.return_value = "mock_token"

        self.mock_client = MagicMock(spec=GooglePhotosUploadClient)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_worker_successful_upload_flow(self):
        self.mock_client.start_resumable_session.return_value = ("https://mock-session-url", 262144)
        self.mock_client.upload_chunks.return_value = "mock_upload_token_xyz"
        self.mock_client.batch_create_media_items.return_value = [
            {
                "success": True,
                "media_item_id": "GPHOTOS_ITEM_12345",
                "product_url": "https://photos.google.com/photo/12345",
                "status_message": "Success",
            }
        ]

        worker = UploadWorker(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=self.workspace_dir,
            job_ids=[self.job_id],
            upload_client=self.mock_client,
        )

        started_jobs = []
        finished_jobs = []
        worker.upload_started.connect(lambda jid, fname: started_jobs.append((jid, fname)))
        worker.upload_finished.connect(lambda jid, succ, msg: finished_jobs.append((jid, succ, msg)))

        worker.run()

        # Verify signals
        self.assertEqual(len(started_jobs), 1)
        self.assertEqual(started_jobs[0][0], self.job_id)
        self.assertEqual(len(finished_jobs), 1)
        self.assertTrue(finished_jobs[0][1])

        # Verify database upload record updated
        rec = self.db.get_upload_by_job_id(self.job_id)
        self.assertIsNotNone(rec)
        self.assertEqual(rec.status, UploadStatus.COMPLETED)
        self.assertEqual(rec.media_item_id, "GPHOTOS_ITEM_12345")
        self.assertEqual(rec.product_url, "https://photos.google.com/photo/12345")

        # Verify linked job status updated to UPLOADED
        updated_job = self.db.get_job_by_id(self.job_id)
        self.assertEqual(updated_job.status, JobStatus.UPLOADED)

        # STRICT SAFETY CHECK: Original camera source file MUST be completely untouched
        self.assertTrue(os.path.exists(self.source_video))
        with open(self.source_video, "rb") as f:
            source_hash_after = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(self.source_hash_before, source_hash_after)

    def test_worker_pre_upload_validation_failure(self):
        # Tamper with processed file to trigger validation failure
        with open(self.processed_video, "wb") as f:
            f.write(b"CORRUPTED_BYTES")

        worker = UploadWorker(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=self.workspace_dir,
            job_ids=[self.job_id],
            upload_client=self.mock_client,
        )

        finished_jobs = []
        worker.upload_finished.connect(lambda jid, succ, msg: finished_jobs.append((jid, succ, msg)))

        worker.run()

        self.assertEqual(len(finished_jobs), 1)
        self.assertFalse(finished_jobs[0][1])  # Succeeded = False
        self.assertIn("Integrity check failed", finished_jobs[0][2])

        # Verify client upload was NEVER called
        self.mock_client.start_resumable_session.assert_not_called()
        self.mock_client.upload_chunks.assert_not_called()

        # Database record should be FAILED
        rec = self.db.get_upload_by_job_id(self.job_id)
        self.assertEqual(rec.status, UploadStatus.FAILED)

    def test_worker_resumes_existing_upload_session(self):
        # Insert existing in-progress upload record
        initial_rec = UploadRecord(
            job_id=self.job_id,
            output_path=self.processed_video,
            original_filename="C0001_rot90ccw.mp4",
            file_size=len(self.processed_content),
            file_hash=self.processed_hash,
            status=UploadStatus.UPLOADING,
            resumable_session_url="https://resumable-existing-url",
            uploaded_bytes=500,
            total_bytes=len(self.processed_content),
        )
        created_rec = self.db.create_upload_record(initial_rec)
        upload_id = created_rec.id
        self.db.update_upload_session(upload_id, "https://resumable-existing-url")

        # Mock offset discovery and resume
        self.mock_client.query_session_offset.return_value = 500
        self.mock_client.upload_chunks.return_value = "resumed_token"
        self.mock_client.batch_create_media_items.return_value = [
            {"success": True, "media_item_id": "RESUMED_ID", "status_message": "Success"}
        ]

        worker = UploadWorker(
            db=self.db,
            auth_manager=self.auth_manager,
            workspace_root=self.workspace_dir,
            job_ids=[self.job_id],
            upload_client=self.mock_client,
        )

        worker.run()

        # Start session should NOT have been called because existing session was resumed
        self.mock_client.start_resumable_session.assert_not_called()
        self.mock_client.query_session_offset.assert_called_once()
        self.mock_client.upload_chunks.assert_called_once()

        # Verify upload chunk was called with start_offset=500
        call_kwargs = self.mock_client.upload_chunks.call_args[1]
        self.assertEqual(call_kwargs["start_offset"], 500)

        # Record should be COMPLETED
        updated_rec = self.db.get_upload_by_id(upload_id)
        self.assertEqual(updated_rec.status, UploadStatus.COMPLETED)

    def test_crash_recovery_resets_inflight_uploads(self):
        # Create an upload record stuck in UPLOADING status
        stuck_rec = UploadRecord(
            job_id=self.job_id,
            output_path=self.processed_video,
            original_filename="C0001_rot90ccw.mp4",
            file_size=len(self.processed_content),
            file_hash=self.processed_hash,
            status=UploadStatus.UPLOADING,
            uploaded_bytes=1000,
            total_bytes=len(self.processed_content),
        )
        created_stuck = self.db.create_upload_record(stuck_rec)
        upload_id = created_stuck.id

        # Simulate crash recovery on app launch
        recovered_count = self.db.recover_interrupted_uploads()
        self.assertEqual(recovered_count, 1)

        rec = self.db.get_upload_by_id(upload_id)
        self.assertEqual(rec.status, UploadStatus.FAILED)
        self.assertIn("application restart", rec.error_message)


if __name__ == "__main__":
    unittest.main()
