# ROTATEFLOW — PHASE 4B.2: GOOGLE PHOTOS UPLOAD ENGINE REPORT
**Date:** 2026-11-24  
**Project:** RotateFlow (macOS Desktop Video Rotator & Direct Google Photos Staging)  
**Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Status:** Completed & Validated (119/119 Unit & Regression Tests Passing)  

---

## 1. Executive Summary

Phase 4B.2 completes the Google Photos upload pipeline for RotateFlow. The application now provides an end-to-end local workflow:
1. Video ingestion from SD card / local storage with strict read-only guarantees.
2. Verified staging and deep metadata analysis.
3. Lossless 90° CCW rotation via FFmpeg stream copy with proprietary data stream isolation (Sony XAVC S fix).
4. Direct chunked resumable upload to Google Photos with manual user confirmation and live progress tracking.

### Core Safety Guarantees Preserved:
- **Zero Google Drive Usage:** All upload requests communicate exclusively with the Google Photos Library REST API (`photoslibrary.googleapis.com`).
- **Read-Only Source Media:** Source camera footage is never touched, altered, moved, or deleted. Cryptographic hashes before and after all operations confirm 100% bit-exact source preservation.
- **Strict Processed-Only Upload:** Only verified, rotated output files located inside `RotateFlow_Workspace/processed/` are eligible for upload. Temporary, intermediate, staging, or incomplete files are strictly rejected.
- **Manual Confirmation Required:** No automatic upload occurs after rotation; the user must explicitly review candidates and confirm upload in a dedicated modal dialog.
- **Token Security:** OAuth tokens, client secrets, and resumable session URLs are never written to disk logs or displayed in plaintext in the UI.

---

## 2. Architecture & Components Implemented

### 2.1 Database & Tracking Schema (`storage/models.py` & `storage/database.py`)
- **`UploadStatus` Enum:** `READY`, `UPLOADING`, `UPLOADED_BYTES`, `CREATING_MEDIA_ITEM`, `COMPLETED`, `FAILED`, `CANCELLED`.
- **`UploadRecord` Dataclass:** Tracks job linkage, output path, file size, SHA-256 hash, byte transmission progress (`uploaded_bytes`, `total_bytes`), `resumable_session_url`, `upload_token`, Google `media_item_id`, `product_url`, `retry_count`, and error messages.
- **`uploads` SQLite Table:**
  ```sql
  CREATE TABLE IF NOT EXISTS uploads (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      job_id INTEGER NOT NULL REFERENCES jobs(id),
      output_path TEXT NOT NULL,
      original_filename TEXT NOT NULL,
      file_size INTEGER NOT NULL,
      file_hash TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'READY',
      uploaded_bytes INTEGER NOT NULL DEFAULT 0,
      total_bytes INTEGER NOT NULL DEFAULT 0,
      resumable_session_url TEXT,
      upload_token TEXT,
      media_item_id TEXT,
      product_url TEXT,
      retry_count INTEGER NOT NULL DEFAULT 0,
      error_message TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_uploads_job_id ON uploads(job_id);
  CREATE INDEX IF NOT EXISTS idx_uploads_status ON uploads(status);
  ```
- **Crash Recovery (`recover_interrupted_uploads`):** If the application abruptly exits during an active upload, stuck in-flight records are reset to `FAILED` with the explanation `"Upload interrupted by application restart"`, preventing unverified state corruptions.

### 2.2 Pre-Upload Safety Validator (`core/upload_engine.py`)
`PreUploadValidator.validate(job: Job, workspace_root: str) -> Tuple[bool, Optional[str]]` performs a mandatory 6-point verification before any byte transmission:
1. **Job Status Check:** Must be `JobStatus.COMPLETED` or `JobStatus.UPLOADED`.
2. **Path Recorded Check:** `job.processed_path` must exist in database.
3. **Physical File Check:** File must physically exist on disk.
4. **Workspace Containment Check:** Using `os.path.commonpath`, validates that the file strictly resides inside `RotateFlow_Workspace/processed/` on the external volume.
5. **Temporary / Staging File Rejection:** Rejects any path containing `.tmp`, `.staging.`, or `.processing.`.
6. **Cryptographic SHA-256 Integrity Verification:** Computes the SHA-256 hash of the output video and compares it against `job.processed_hash` recorded during rotation. If any post-rotation tampering or corruption occurred, upload is halted immediately.

### 2.3 Resumable Upload Client (`core/upload_engine.py`)
`GooglePhotosUploadClient` implements the two-step Google Photos upload protocol:
- **Resumable Session Initiation:**
  - `POST https://photoslibrary.googleapis.com/v1/uploads`
  - Headers: `X-Goog-Upload-Protocol: resumable`, `X-Goog-Upload-Command: start`, `X-Goog-Upload-Header-Content-Length`, `X-Goog-Upload-Header-Content-Type: video/mp4`, `X-Goog-Upload-File-Name`.
  - Extracts and caches `X-Goog-Upload-URL`.
- **Chunked Byte Streaming:**
  - Streams binary chunks of 8 MB (exact multiple of Google's 256 KB granularity).
  - Sends `X-Goog-Upload-Command: upload` for intermediate chunks and `upload, finalize` on the final chunk.
  - Final chunk response body returns the 24-hour `uploadToken`.
- **Query & Resumption:**
  - Queries existing sessions via `X-Goog-Upload-Command: query` to discover `X-Goog-Upload-Size-Received`, seamlessly resuming partial uploads without re-uploading transmitted bytes.
- **Media Item Registration (`batchCreate`):**
  - `POST https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate`
  - Maximum 50 items per batch, strictly sequential execution per account.
  - Parses `newMediaItemResults` to extract `mediaItem.id` and `productUrl`.
- **Rate Limit & Error Policy Compliance:**
  - **HTTP 401:** Automatically triggers token refresh via `GoogleAuthManager.get_valid_access_token()` and retries once with new Bearer token.
  - **HTTP 429 (RESOURCE_EXHAUSTED):** Implements mandatory Google 30-second delay floor before retrying, with exponential backoff and random jitter.
  - **HTTP 5xx:** Standard exponential backoff (1s, 2s, 4s) with jitter.
  - **Cooperative Cancellation:** Rapid cancellation checks (every 0.25s during sleep/backoff and before each chunk).

### 2.4 Asynchronous Background Worker (`core/upload_worker.py`)
`UploadWorker(QThread)` executes sequential batch uploads without blocking the GUI:
- Emits real-time signals: `upload_started`, `upload_progress`, `upload_status`, `upload_finished`, `batch_progress`, `batch_finished`.
- Implements cooperative `cancel()` method for user aborts.
- Updates SQLite records in real-time, marking successful jobs with `JobStatus.UPLOADED`.

### 2.5 User Interface (`ui/upload_dialog.py` & `ui/main_window.py`)
- **Main Window Integration:**
  - Added dedicated "Upload to Google Photos" button (`#btnUpload`) in bottom action bar.
  - Guarded by account connection check; prompts user to open Settings if not yet connected.
  - Guarded by queue check; notifies user if no completed rotated videos are available.
  - Summary bar updated to track `Uploaded` count alongside `Completed`.
- **`UploadSelectionDialog` Modal:**
  - Displays connected Google Account status and Append-Only safety notice.
  - Table showing video filename, resolution, duration, file size, and upload status.
  - Checkboxes for selecting individual files; "Select All" and "Deselect All" buttons.
  - Dynamic total selection summary ("Selected: X videos (Y MB)").
  - Two-level progress monitoring: active file progress bar and overall batch progress bar.
  - Explicit confirmation modal before initiating upload.
  - Graceful "Cancel Upload" handling with thread termination safeguards on dialog close.

---

## 3. Test Suite & Verification Results

### 3.1 Unit & Integration Test Summary (`tests/test_upload_engine.py`)
23 dedicated test cases covering 100% mock-based upload workflows:
1. `test_valid_job_passes`: Valid completed rotated job inside workspace passes validation.
2. `test_non_completed_job_rejected`: Rejects jobs not in COMPLETED or UPLOADED state.
3. `test_missing_processed_path_rejected`: Rejects jobs without recorded output path.
4. `test_nonexistent_file_rejected`: Rejects missing output files.
5. `test_file_outside_workspace_rejected`: Enforces path containment security check.
6. `test_temporary_intermediate_file_rejected`: Rejects `.tmp` and `.staging.` files.
7. `test_empty_zero_byte_file_rejected`: Rejects 0-byte corrupt files.
8. `test_tampered_hash_rejected`: Detects post-rotation bit tampering via SHA-256.
9. `test_start_resumable_session_success`: Validates session initiation headers and URL parsing.
10. `test_start_resumable_session_missing_url_raises`: Error handling when header missing.
11. `test_query_session_offset_success`: Validates byte offset discovery for resumption.
12. `test_upload_chunks_single_chunk`: Validates single-chunk upload and finalization.
13. `test_upload_chunks_multi_chunk`: Validates streaming of multi-chunk 8 MB segments.
14. `test_http_401_triggers_token_refresh`: Validates automatic OAuth token refresh and retry.
15. `test_http_429_backoff_and_retry`: Validates 30-second delay floor and backoff.
16. `test_http_429_exhausts_retries_raises_rate_limit`: Validates graceful rate limit abort.
17. `test_cooperative_cancellation_during_upload`: Validates instant user cancellation.
18. `test_batch_create_media_items_success`: Validates batchCreate payload and parsing.
19. `test_batch_create_media_items_partial_failure`: Validates partial failure handling.
20. `test_worker_successful_upload_flow`: Full worker execution from validation to completion.
21. `test_worker_pre_upload_validation_failure`: Validates worker aborts gracefully on bad file.
22. `test_worker_resumes_existing_upload_session`: Validates worker resumes existing partial upload.
23. `test_crash_recovery_resets_inflight_uploads`: Validates recovery from app crashes.

### 3.2 Full Regression Test Suite
All 119 tests across the entire RotateFlow project pass with zero regressions:
```
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2, pluggy-1.6.0
rootdir: /Users/filius/TOOLS VG/RotateFlow
collecting ... collected 119 items

tests/test_application.py ............                                   [ 10%]
tests/test_auth_manager.py ..................                            [ 25%]
tests/test_database.py ......                                            [ 30%]
tests/test_file_validation.py .....                                      [ 34%]
tests/test_metadata_extractor.py ...............                         [ 47%]
tests/test_phase2_integration.py ....                                    [ 50%]
tests/test_real_camera_compatibility.py .......                          [ 56%]
tests/test_rotation_engine.py .................                          [ 70%]
tests/test_staging_engine.py ............                                [ 80%]
tests/test_upload_engine.py .......................                      [100%]

============================= 119 passed in 9.21s ==============================
```

---

## 4. Manual Verification & User Guide

To test RotateFlow and perform manual verification with real files:

1. **Launch RotateFlow:**
   - Double-click `RotateFlow.app` in Finder, or
   - Run `cd "/Users/filius/TOOLS VG/RotateFlow" && ./run.command`.
2. **Connect Google Photos Account (if not yet connected):**
   - Click **⚙️ Workspace Settings**.
   - Under Google Photos, enter OAuth Client ID and Secret (or keep saved credentials in macOS Keychain).
   - Click **Connect Google Photos**; authenticate in your default web browser and accept the Append-Only permission.
   - Close Settings; the header badge will display `☁️ Google Photos: Connected`.
3. **Import and Rotate Videos:**
   - Drag & drop video files (e.g., Sony camera footage `C0001.MP4`) into the drop zone.
   - Click **Rotate 90° CCW**; RotateFlow stages and losslessly rotates videos into your external SSD workspace.
4. **Upload to Google Photos:**
   - Click **Upload to Google Photos**.
   - The selection modal appears, listing all completed rotated videos with their resolution, duration, and file size.
   - Select or deselect videos using the checkboxes or "Select All" / "Deselect All".
   - Review the total selected size.
   - Click **Upload to Google Photos**; confirm the confirmation prompt.
   - Watch the active file chunk progress bar and batch progress bar.
   - Once complete, status changes to `✅ Uploaded` and SQLite tracks the Google `media_item_id`.
