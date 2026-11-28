# RotateFlow — Phase 2.2: Metadata & Staging Reliability Corrections Report

**Project:** RotateFlow  
**Dedicated Directory:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS 26.6.2 (Darwin arm64, Apple Silicon M4)  
**Date:** November 24, 2026  
**Implementation Phase:** Phase 2.2 (Metadata & Staging Reliability Corrections)  
**Status:** COMPLETE — All 4 audit recommendations resolved, 52/52 automated tests passing.

---

## 1. Executive Summary

Phase 2.2 directly addressed and eliminated the four critical reliability and integrity risks identified during the Phase 2.1 technical audit (`docs/PHASE2_1_AUDIT_REPORT.md`). 

All corrections were implemented under strict safety boundaries: original source videos were never modified, all work remained strictly isolated within the project directory, no global dependencies were altered, and no actual video rotation (Phase 3) was initiated.

### Key Corrections Delivered
1. **Dimension Heuristics Completely Removed:** Eliminated all logic inferring video rotation intent from aspect ratio or pixel dimensions (`width > height` or `height > width`). A vertical/portrait video is never assumed to be rotated or unrotated; rotation decisions strictly depend on validated metadata.
2. **Stream-Specific Metadata Extraction:** Replaced global regex scanning with an isolated stream-block parser. Display matrix side data and legacy rotate tags are now extracted strictly from the isolated primary video stream block (`Stream #0:X`). Audio metadata and secondary attachment/thumbnail streams can no longer contaminate primary video rotation. Multi-video stream ambiguity is formally detected and routed to `NEEDS_REVIEW`.
3. **Explicit Rotation Confidence States (`RotationConfidence`):** Introduced a 6-state confidence enum (`CONFIRMED_ZERO`, `CONFIRMED_ROTATION`, `MISSING`, `UNPARSEABLE`, `CONFLICTING`, `UNSUPPORTED`). Eliminated false zero-degree defaults when metadata is missing or unparseable. SQLite database schema was additively migrated, and the UI dynamically surfaces confidence states.
4. **Conservative Orphan Cleanup:** Implemented `StagingEngine.cleanup_orphaned_staging_files` with strict file pattern matching (`<filename>.staging.<32hex>.tmp`), database active job verification, and conservative preservation of unknown files and completed media. Integrated into `MainWindow` startup recovery.
5. **Test Suite Expansion:** Expanded test coverage from 40 to 52 automated tests across 6 modules, verifying all 17 required Phase 2.2 scenarios with 100% pass rate.

---

## 2. Detailed Technical Implementations

### 2.1 Elimination of Dimension-Based Heuristics
* **Problem in Phase 2:** If rotation metadata was absent, `MetadataExtractor` evaluated `if height > width: rotation_needed = False`, which incorrectly assumed that vertical videos were already upright and never needed counterclockwise rotation.
* **Correction in Phase 2.2:** Lines 458–463 of `core/metadata_extractor.py`:
  ```python
  else:
      # Missing metadata (MISSING) - MUST NEVER BECOME 0° SILENTLY
      meta.existing_rotation = None
      meta.rotation_source = "none"
      meta.rotation_confidence = RotationConfidence.MISSING
      meta.rotation_needed = None  # No metadata; does not invent a rotation requirement
  ```
  Neither landscape nor portrait aspect ratios determine rotation.

### 2.2 Stream-Scoped Parsing Engine
* **Problem in Phase 2:** Global regexes scanned the entire `stderr` output of `ffmpeg -i <file>`. If an audio stream had a tag or a secondary video stream (such as embedded poster/cover art) had a rotation tag, it could overwrite primary video metadata.
* **Correction in Phase 2.2:**
  1. `_extract_via_ffmpeg` parses discrete stream blocks using regular expression matching:
     `r"(?:^|\n)\s*Stream #(\d+):(\d+)(?:\[0x\w+\])?(?:\([^)]*\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*(.*?)(?=\n\s*Stream #\d+:\d+|\n\S|\Z)"`
  2. `_select_primary_video_stream` filters attached pictures (`attached pic`, cover art, thumbnails).
  3. If multiple non-attachment video streams exist without an explicit `(default)` marker, `is_ambiguous_primary_video` is set to `True`, confidence is marked `UNPARSEABLE`, and `PipelineWorker` marks the job `JobStatus.NEEDS_REVIEW`.
  4. Display matrix and rotate tags are parsed strictly within the selected primary video stream block (`v_body`).

### 2.3 Explicit Rotation Confidence & False 0° Elimination
* Added `RotationConfidence` enum to `storage/models.py`:
  * `CONFIRMED_ZERO`: Explicitly verified 0° rotation (eligible for Rotate Left 90° CCW).
  * `CONFIRMED_ROTATION`: Valid rotation metadata detected (90°, 180°, 270°).
  * `MISSING`: No rotation metadata found in container or streams (`existing_rotation = None`, `rotation_needed = None`).
  * `UNPARSEABLE`: Metadata exists or stream structure is ambiguous but uninterpretable (`rotation_needed = False`, `NEEDS_REVIEW`).
  * `CONFLICTING`: Disagreement between display matrix and legacy tag (`NEEDS_REVIEW`).
  * `UNSUPPORTED`: Non-orthogonal angle such as 45° (`NEEDS_REVIEW`).
* **Database Migration:** Added `rotation_confidence: "TEXT"` to `COLUMNS_SCHEMA` in `storage/database.py` with automatic schema self-healing/migration.
* **UI Representation:** `Job.formatted_rotation` formats confidence clearly in the queue table:
  * `"0° (Confirmed)"`
  * `"90°"`, `"180°"`, `"270°"`
  * `"Missing Metadata"`
  * `"⚠️ Conflicting"`
  * `"⚠️ Unparseable"`
  * `"⚠️ Unsupported (<deg>°)"`

### 2.4 Conservative Orphan Staging Cleanup
* Added `CleanupReport` dataclass and `cleanup_orphaned_staging_files(workspace_root, db=None)` to `core/staging_engine.py`.
* **Safety Rules Enforced:**
  1. **Strict Path Restriction:** Only inspects `<workspace_root>/RotateFlow_Workspace/staging`. Never scans any parent or sister directories.
  2. **Strict Regex Matching:** Only matches exact pattern `^(.+)\.staging\.([0-9a-f]{32})\.tmp$`.
  3. **Zero Collateral Damage:** Completed videos (`*.mp4`, `*.mov`) and unknown files (`*.txt`, etc.) are ignored and preserved untouched.
  4. **Active Job Safeguard:** Queries SQLite database for jobs in `JobStatus.STAGING`. Any temp file associated with an active staging operation is retained.
  5. **Uncertain Ownership Safeguard:** If a database is provided and the filename is not recognized, the file is retained and reported.
* **Startup Hook:** Integrated directly into `MainWindow.__init__` alongside `self.db.recover_interrupted_jobs()`.

---

## 3. Verification & Automated Test Results

The test suite was run inside the isolated virtual environment (`.venv/bin/pytest tests/ -v`).

```text
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2, pluggy-1.6.0 -- RotateFlow/.venv/bin/python3
rootdir: /Users/filius/TOOLS VG/RotateFlow
collected 52 items

tests/test_application.py::test_main_window_renders_and_initializes PASSED [  1%]
tests/test_application.py::test_drag_and_drop_multiple_mp4_and_mov PASSED [  3%]
tests/test_application.py::test_reject_unsupported_files PASSED          [  5%]
tests/test_application.py::test_duplicate_prevention_in_ui PASSED        [  7%]
tests/test_application.py::test_external_drive_disconnection_detection PASSED [  9%]
tests/test_application.py::test_queue_persists_across_restart PASSED     [ 11%]
tests/test_application.py::test_drop_multiple_mov_files PASSED           [ 13%]
tests/test_application.py::test_clear_queue_action PASSED                [ 15%]
tests/test_application.py::test_workspace_directory_selection_and_persistence PASSED [ 17%]
tests/test_application.py::test_clean_application_shutdown PASSED        [ 19%]
tests/test_database.py::test_database_initialization PASSED              [ 21%]
tests/test_database.py::test_insert_and_retrieve_job PASSED              [ 23%]
tests/test_database.py::test_duplicate_prevention PASSED                 [ 25%]
tests/test_database.py::test_update_job_status PASSED                    [ 26%]
tests/test_database.py::test_clear_all_jobs PASSED                       [ 28%]
tests/test_database.py::test_queue_records_survive_application_restart PASSED [ 30%]
tests/test_file_validation.py::test_valid_mp4_and_mov PASSED             [ 32%]
tests/test_file_validation.py::test_unsupported_extensions PASSED        [ 34%]
tests/test_file_validation.py::test_missing_and_empty_files PASSED       [ 36%]
tests/test_file_validation.py::test_batch_validation_and_duplicate_prevention PASSED [ 38%]
tests/test_file_validation.py::test_source_files_never_modified PASSED   [ 40%]
tests/test_metadata_extractor.py::test_standard_video_metadata PASSED    [ 42%]
tests/test_metadata_extractor.py::test_silent_video_metadata PASSED      [ 44%]
tests/test_metadata_extractor.py::test_audio_only_rejection PASSED       [ 46%]
tests/test_metadata_extractor.py::test_missing_or_corrupted_file PASSED  [ 48%]
tests/test_metadata_extractor.py::test_portrait_dimension_without_rotation_metadata PASSED [ 50%]
tests/test_metadata_extractor.py::test_confirmed_zero_rotation_metadata PASSED [ 51%]
tests/test_metadata_extractor.py::test_confirmed_90_degree_rotation PASSED [ 53%]
tests/test_metadata_extractor.py::test_confirmed_180_degree_rotation PASSED [ 55%]
tests/test_metadata_extractor.py::test_confirmed_270_degree_rotation PASSED [ 57%]
tests/test_metadata_extractor.py::test_unparseable_rotation_metadata PASSED [ 59%]
tests/test_metadata_extractor.py::test_conflicting_rotation_detection PASSED [ 61%]
tests/test_metadata_extractor.py::test_invalid_non_orthogonal_rotation PASSED [ 63%]
tests/test_metadata_extractor.py::test_audio_stream_metadata_isolation PASSED [ 65%]
tests/test_metadata_extractor.py::test_secondary_video_stream_isolation PASSED [ 67%]
tests/test_metadata_extractor.py::test_multiple_video_streams_ambiguity PASSED [ 69%]
tests/test_phase2_integration.py::test_pipeline_worker_end_to_end PASSED [ 71%]
tests/test_phase2_integration.py::test_pipeline_worker_flags_needs_review_on_ambiguity_or_conflict PASSED [ 73%]
tests/test_phase2_integration.py::test_interrupted_staging_and_recovery PASSED [ 75%]
tests/test_phase2_integration.py::test_ui_stage_and_analyze_action PASSED [ 76%]
tests/test_staging_engine.py::test_single_file_staging PASSED            [ 78%]
tests/test_staging_engine.py::test_multiple_file_staging PASSED          [ 80%]
tests/test_staging_engine.py::test_large_file_streaming_copy PASSED      [ 82%]
tests/test_staging_engine.py::test_source_preservation_and_immutability PASSED [ 84%]
tests/test_staging_engine.py::test_source_modification_during_copying PASSED [ 86%]
tests/test_staging_engine.py::test_duplicate_destination_and_protection PASSED [ 88%]
tests/test_staging_engine.py::test_insufficient_external_storage_preflight PASSED [ 90%]
tests/test_staging_engine.py::test_external_drive_disconnection_simulation PASSED [ 92%]
tests/test_staging_engine.py::test_cleanup_orphaned_staging_files_removes_stale_temp_files PASSED [ 94%]
tests/test_staging_engine.py::test_cleanup_preserves_active_staging_jobs PASSED [ 96%]
tests/test_staging_engine.py::test_cleanup_preserves_unknown_and_non_matching_files PASSED [ 98%]
tests/test_staging_engine.py::test_cleanup_preserves_completed_staged_videos PASSED [100%]

============================== 52 passed in 1.62s ==============================
```

### Coverage of 17 Required Phase 2.2 Test Scenarios

| # | Scenario | Test Function | Result |
|---|---|---|:---:|
| 1 | Portrait video without rotation metadata | `test_portrait_dimension_without_rotation_metadata` | PASS |
| 2 | Landscape video without rotation metadata | `test_standard_video_metadata` | PASS |
| 3 | Confirmed zero-degree metadata | `test_confirmed_zero_rotation_metadata` | PASS |
| 4 | Confirmed 90-degree rotation | `test_confirmed_90_degree_rotation` | PASS |
| 5 | Confirmed 180-degree rotation | `test_confirmed_180_degree_rotation` | PASS |
| 6 | Confirmed 270-degree rotation | `test_confirmed_270_degree_rotation` | PASS |
| 7 | Missing rotation metadata | `test_standard_video_metadata` | PASS |
| 8 | Unparseable rotation metadata | `test_unparseable_rotation_metadata` | PASS |
| 9 | Conflicting display matrix & legacy tag | `test_conflicting_rotation_detection` | PASS |
| 10 | Audio stream metadata isolation | `test_audio_stream_metadata_isolation` | PASS |
| 11 | Secondary video stream isolation | `test_secondary_video_stream_isolation` | PASS |
| 12 | Ambiguous multiple video streams | `test_multiple_video_streams_ambiguity` | PASS |
| 13 | Orphaned temp file cleanup | `test_cleanup_orphaned_staging_files_removes_stale_temp_files` | PASS |
| 14 | Active staging temp file preservation | `test_cleanup_preserves_active_staging_jobs` | PASS |
| 15 | Unknown files preservation | `test_cleanup_preserves_unknown_and_non_matching_files` | PASS |
| 16 | Completed video files preservation | `test_cleanup_preserves_completed_staged_videos` | PASS |
| 17 | Worker & recovery integration | `test_pipeline_worker_end_to_end`, `test_pipeline_worker_flags_needs_review_on_ambiguity_or_conflict` | PASS |

---

## 4. Compliance with Non-Negotiable Safety Rules

* **Rule 1 & 2 (Source Immutability):** Original files opened with read-only permissions (`"rb"`). Verified in `test_source_preservation_and_immutability`.
* **Rule 3 & 4 (Destination Protection):** Files staged into isolated `RotateFlow_Workspace/staging` with collision-prevention suffixes (`video_1.mp4`).
* **Rule 5 & 6 (Validation & Verification):** SHA-256 verified before atomic rename; mid-stream tampering detected and rejected.
* **Rule 13 & 14 (Project Isolation & No Deploy):** All modifications contained inside `/Users/filius/TOOLS VG/RotateFlow`. No git commits, pushes, or deployments performed.

---

## 5. Phase 3 Readiness Recommendation

With all 4 audit recommendations implemented, verified, and backed by 52 passing automated tests, the application foundation, staging engine, and metadata analysis subsystem are in a robust state.

The project is now fully prepared to proceed to **Phase 3: Lossless Metadata Rotation Engine & Output Verification** upon explicit user instruction.
