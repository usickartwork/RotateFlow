# RotateFlow — Phase 2 Report: Import Engine & Deep Metadata Analysis

**Project:** RotateFlow  
**Dedicated Path:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS 26.6.2 (Darwin arm64, Apple Silicon M4)  
**Date:** November 24, 2026  
**Status:** Completed & Validated (40/40 Tests Passed)  

---

## 1. Executive Summary

Phase 2 established the verified staging pipeline and deep metadata analysis engine for RotateFlow. The system safely transitions videos from untrusted or removable sources (e.g. SD cards, camera storage, external Finder locations) into a dedicated project workspace on a user-designated external storage drive.

Key accomplishments:
1. **Zero Source Modification:** Source files and SD cards are treated as read-only. Source file SHA-256 digests and file modification times were verified bit-for-bit identical before and after all operations.
2. **Atomic & Verified Streaming Staging:** Implemented chunked 1 MB streaming copies with live SHA-256 digest computation, hardware `fsync`, post-copy byte verification, and atomic rename. Incomplete copies are safely discarded, and existing destination files are protected from overwrite.
3. **Storage Preflight:** Before starting copies, RotateFlow computes the batch payload, checks external drive capacity with a 20% safety margin, and warns if storage is insufficient or if the volume is unmounted.
4. **Deep Metadata Extraction & FFprobe Fallback:** Inspects container format, video codec, audio codec, stream counts, resolution, frame rate, duration, bitrate, file size, pixel format, creation timestamps, and rotation side data. Employs a dual-mode engine: utilizes `ffprobe` when available, and transparently falls back to the native `ffmpeg -i` inspection without requiring external third-party binary downloads.
5. **Conservative Double-Rotation Detection:** Accurately isolates display matrix side data, legacy metadata tags, non-orthogonal angles, and conflicting metadata. Videos already rotated 270° (-90°) or native vertical recordings are flagged to prevent unintended double-rotation.
6. **Asynchronous Background Processing & UI Integration:** Non-blocking `PipelineWorker` runs staging and analysis off the main UI thread. Table columns and summary statistics update in real-time.
7. **Crash Recovery:** Interrupted staging operations are automatically recovered upon application startup.

---

## 2. Files Created & Modified

All changes remain strictly isolated within `/Users/filius/TOOLS VG/RotateFlow`:

```text
RotateFlow/
├── core/
│   ├── staging_engine.py           # [NEW] Atomic streaming staging, SHA-256 verify, preflight
│   ├── metadata_extractor.py       # [NEW] Deep metadata analysis & double-rotation detector
│   ├── pipeline_worker.py          # [NEW] Asynchronous QThread worker for batch execution
│   └── __init__.py                 # [MODIFIED] Exported Phase 2 engines
├── storage/
│   ├── models.py                   # [MODIFIED] Added Phase 2 fields, JobStatus enum values, duration formatting
│   └── database.py                 # [MODIFIED] Additive column migrations & crash recovery
├── ui/
│   ├── queue_widget.py             # [MODIFIED] 7-column layout (Filename, Size, Resolution, Duration, Codec, Rotation, Status)
│   └── main_window.py              # [MODIFIED] Stage & Analyze button, worker lifecycle, recovery, summary stats
├── tests/
│   ├── test_staging_engine.py      # [NEW] Tests 1-11 (atomic staging, hashing, source immutability, disconnects)
│   ├── test_metadata_extractor.py  # [NEW] Tests 12-18 (deep metadata, silent media, rotation detection)
│   ├── test_phase2_integration.py  # [NEW] Tests 19-20 (end-to-end pipeline worker, restart recovery, UI updates)
│   ├── test_application.py         # [MODIFIED] Main window tests updated for 7-column layout
│   └── test_file_validation.py     # [PRESERVED] 100% passing
└── docs/
    └── PHASE2_REPORT.md            # [NEW] Phase 2 comprehensive technical report
```

* **Files Modified Outside the Project:** None. Zero files were created or modified outside `/Users/filius/TOOLS VG/RotateFlow`.

---

## 3. Pre-Implementation Audit & Binary Status

| Component | Status | Details |
| :--- | :--- | :--- |
| **FFmpeg Binary** |  Available | `/Users/filius/.local/bin/ffmpeg` (v7.1 ARM64, Apple Silicon neon, VideoToolbox) |
| **FFprobe Binary** | ℹ️ Sibling Missing | Standalone `ffprobe` binary is not in PATH or `imageio_ffmpeg` bundle. |
| **Resolution Approach** |  Native Dual-Engine | Built `MetadataExtractor` with dual-engine architecture: executes `ffprobe -print_format json` if an `ffprobe` path is discovered, and transparently uses the verified `/Users/filius/.local/bin/ffmpeg -i` engine as a built-in fallback. Zero third-party downloads were needed. |
| **Virtual Environment** |  Isolated | Python 3.9.6 in `.venv` with `PySide6==6.9.3` and `pytest==8.4.2`. |
| **External Workspace** |  Enforced | Designated external volume required; warns if drive is unmounted or read-only. |

---

## 4. Database Schema Migration

The SQLite database manager was updated with automatic additive migration:

```sql
-- Additive columns migrated into 'jobs' table
ALTER TABLE jobs ADD COLUMN staged_path TEXT;
ALTER TABLE jobs ADD COLUMN source_hash TEXT;
ALTER TABLE jobs ADD COLUMN staged_hash TEXT;
ALTER TABLE jobs ADD COLUMN metadata_json TEXT;
ALTER TABLE jobs ADD COLUMN resolution TEXT;
ALTER TABLE jobs ADD COLUMN duration REAL;
ALTER TABLE jobs ADD COLUMN video_codec TEXT;
ALTER TABLE jobs ADD COLUMN audio_codec TEXT;
ALTER TABLE jobs ADD COLUMN existing_rotation INTEGER;
ALTER TABLE jobs ADD COLUMN rotation_source TEXT;
ALTER TABLE jobs ADD COLUMN rotation_needed INTEGER;
ALTER TABLE jobs ADD COLUMN error_message TEXT;
```

### Crash Recovery Mechanism
Upon application startup, `recover_interrupted_jobs()` queries for transient states:
* Any job stuck in `STAGING` (e.g. from power cut or crash) is safely reset to `PENDING`.
* Any job stuck in `ANALYZING` is reset to `STAGED`.

---

## 5. Staging Workflow & SHA-256 Verification

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant UI as RotateFlow UI
    participant Worker as PipelineWorker
    participant Stage as StagingEngine
    participant Ext as External Drive (Workspace)
    participant Meta as MetadataExtractor
    participant DB as SQLite Database

    User->>UI: Click "Stage & Analyze"
    UI->>Stage: check_preflight(jobs, workspace_dir)
    Stage-->>UI: Preflight OK (Capacity verified)
    UI->>Worker: start()
    loop For Each Job
        Worker->>DB: update_job_status(job_id, STAGING)
        Worker->>Stage: stage_file(job, workspace_dir)
        Stage->>Ext: Stream read source (1 MB chunks) & write to .staging.<uuid>.tmp
        Stage->>Stage: Compute source SHA-256 during read
        Stage->>Ext: Flush & fsync file to disk
        Stage->>Stage: Compute staged SHA-256 from temp file
        Stage->>Stage: Verify source_sha256 == staged_sha256 & size match
        Stage->>Stage: Re-stat source (verify mtime and size unchanged)
        Stage->>Ext: Atomic rename to final destination
        Stage-->>Worker: StagingResult(success, staged_path, hashes)
        Worker->>DB: update_job_staging(job_id, STAGED, staged_path, hashes)
        Worker->>DB: update_job_status(job_id, ANALYZING)
        Worker->>Meta: extract_metadata(staged_path)
        Meta-->>Worker: MediaMetadata(resolution, codecs, rotation)
        Worker->>DB: update_job_metadata(job_id, ANALYZED / NEEDS_REVIEW, ...)
        Worker-->>UI: job_updated(job)
    end
    Worker-->>UI: batch_finished(success_count, fail_count)
```

---

## 6. Rotation Detection Rules

The double-rotation detector enforces conservative validation:
1. **Angle Normalization:** Normalizes angles to `[0, 90, 180, 270]` degrees.
2. **Non-Orthogonal Angles:** Angles not divisible by 90 (e.g. 45°) are flagged as `invalid` and marked `NEEDS_REVIEW`.
3. **Conflicting Metadata:** If display matrix side data conflicts with container metadata tags, the file is flagged as `conflicting` and set to `NEEDS_REVIEW`.
4. **Target Orientation (+270° / -90° CCW):**
   * If `existing_rotation == 270`: Video is already rotated 90° CCW. `rotation_needed = False` to prevent double-rotation.
   * If `existing_rotation == 0` and `width > height`: Landscape video candidate for 90° CCW rotation. `rotation_needed = True`.
   * If `existing_rotation == 0` and `height > width`: Native vertical video. `rotation_needed = False` to prevent rotating upright portrait videos sideways.

---

## 7. Automated Test Results (40/40 Passing)

All 40 automated tests passed in **1.23 seconds**:

```text
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2 -- .venv/bin/python3
rootdir: /Users/filius/TOOLS VG/RotateFlow
collected 40 items

tests/test_application.py::test_main_window_renders_and_initializes PASSED [  2%]
tests/test_application.py::test_drag_and_drop_multiple_mp4_and_mov PASSED [  5%]
tests/test_application.py::test_reject_unsupported_files PASSED          [  7%]
tests/test_application.py::test_duplicate_prevention_in_ui PASSED        [ 10%]
tests/test_application.py::test_external_drive_disconnection_detection PASSED [ 12%]
tests/test_application.py::test_queue_persists_across_restart PASSED     [ 15%]
tests/test_application.py::test_drop_multiple_mov_files PASSED           [ 17%]
tests/test_application.py::test_clear_queue_action PASSED                [ 20%]
tests/test_application.py::test_workspace_directory_selection_and_persistence PASSED [ 22%]
tests/test_application.py::test_clean_application_shutdown PASSED        [ 25%]
tests/test_database.py::test_database_initialization PASSED              [ 27%]
tests/test_database.py::test_insert_and_retrieve_job PASSED              [ 30%]
tests/test_database.py::test_duplicate_prevention PASSED                 [ 32%]
tests/test_database.py::test_update_job_status PASSED                    [ 35%]
tests/test_database.py::test_clear_all_jobs PASSED                       [ 37%]
tests/test_database.py::test_queue_records_survive_application_restart PASSED [ 40%]
tests/test_file_validation.py::test_valid_mp4_and_mov PASSED             [ 42%]
tests/test_file_validation.py::test_unsupported_extensions PASSED        [ 45%]
tests/test_file_validation.py::test_missing_and_empty_files PASSED       [ 47%]
tests/test_file_validation.py::test_batch_validation_and_duplicate_prevention PASSED [ 50%]
tests/test_file_validation.py::test_source_files_never_modified PASSED   [ 52%]
tests/test_metadata_extractor.py::test_standard_video_metadata PASSED    [ 55%]
tests/test_metadata_extractor.py::test_silent_video_metadata PASSED      [ 57%]
tests/test_metadata_extractor.py::test_audio_only_rejection PASSED       [ 60%]
tests/test_metadata_extractor.py::test_missing_or_corrupted_file PASSED  [ 62%]
tests/test_metadata_extractor.py::test_displaymatrix_rotation_extraction PASSED [ 65%]
tests/test_metadata_extractor.py::test_conflicting_rotation_detection PASSED [ 67%]
tests/test_metadata_extractor.py::test_invalid_non_orthogonal_rotation PASSED [ 70%]
tests/test_metadata_extractor.py::test_portrait_dimension_without_rotation_metadata PASSED [ 72%]
tests/test_phase2_integration.py::test_pipeline_worker_end_to_end PASSED [ 75%]
tests/test_phase2_integration.py::test_interrupted_staging_and_recovery PASSED [ 77%]
tests/test_phase2_integration.py::test_ui_stage_and_analyze_action PASSED [ 80%]
tests/test_staging_engine.py::test_single_file_staging PASSED            [ 82%]
tests/test_staging_engine.py::test_multiple_file_staging PASSED          [ 85%]
tests/test_staging_engine.py::test_large_file_streaming_copy PASSED      [ 87%]
tests/test_staging_engine.py::test_source_preservation_and_immutability PASSED [ 90%]
tests/test_staging_engine.py::test_source_modification_during_copying PASSED [ 92%]
tests/test_staging_engine.py::test_duplicate_destination_and_protection PASSED [ 95%]
tests/test_staging_engine.py::test_insufficient_external_storage_preflight PASSED [ 97%]
tests/test_staging_engine.py::test_external_drive_disconnection_simulation PASSED [100%]

============================== 40 passed in 1.23s ==============================
```

---

## 8. Confirmations & Acceptance Criteria

| Requirement | Verification | Status |
| :--- | :--- | :---: |
| Source videos strictly unmodified | Hash & mtime verified before and after staging |  Confirmed |
| Staged copies pass SHA-256 verification | Bit-exact source-to-staged hash comparison |  Confirmed |
| Overwrite protection | Collision avoidance with unique filenames |  Confirmed |
| Storage preflight calculation | Required space checked against free disk space |  Confirmed |
| Deep metadata extraction | Container, codecs, resolution, duration, rotation |  Confirmed |
| Double-rotation detection | Conflict detection and orientation rules verified |  Confirmed |
| Interrupted operations recovery | Staging & Analyzing transient state recovery verified |  Confirmed |
| Zero files modified outside project | All changes within `/Users/filius/TOOLS VG/RotateFlow` |  Confirmed |
| All 40 tests passing | 40/40 pytest tests passing |  Confirmed |

---

## 9. Next Recommended Phase

**PHASE 3: Rotation Engine**
1. Implement metadata-only rotation remuxing (`display_rotation 270`, lossless audio and video copy).
2. Implement Apple Silicon VideoToolbox pixel rotation fallback (`h264_videotoolbox` / `transpose=2`).
3. Implement post-rotation output verification (duration check, stream validation, hash tracking).
4. Update SQLite database schema with processed file tracking.
