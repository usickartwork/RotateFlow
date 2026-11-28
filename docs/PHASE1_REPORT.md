# RotateFlow — Phase 1 Report: Desktop Application Foundation

**Project:** RotateFlow  
**Dedicated Path:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS 26.6.2 (Darwin arm64, Apple Silicon M4)  
**Date:** November 24, 2026  
**Status:** Completed & Validated  

---

## 1. Executive Summary

Phase 1 established the foundation for the RotateFlow desktop application. In strict accordance with the project rules, all modifications and dependencies were isolated inside `/Users/filius/TOOLS VG/RotateFlow`. No global system settings, global Python packages, or external projects were modified. Original files dragged into the application remain strictly untouched and unrenamed.

The application starts cleanly, provides a macOS-native user interface, implements multi-file drag-and-drop from Finder and SD cards, validates media formats and accessibility, manages persistent job state via SQLite with WAL mode, and features an external workspace configuration dialog with live disk capacity and disconnect detection.

---

## 2. Files Created & Modified

All files were created inside `/Users/filius/TOOLS VG/RotateFlow`:

```text
RotateFlow/
├── .gitignore                   # Ignores .venv, SQLite journals, caches, and OS artifacts
├── requirements.txt             # Pinned: PySide6==6.9.3, pytest>=7.0.0
├── conftest.py                  # Pytest runner path bootstrap
├── README.md                    # Project overview, architecture, and run instructions
├── main.py                      # Application bootstrap entry point
├── app/
│   ├── __init__.py              # App package exports
│   └── application.py           # RotateFlowApplication lifecycle & metadata manager
├── core/
│   ├── __init__.py              # Core package exports
│   ├── file_validator.py        # Read-only validator for MP4/MOV, duplicates, and permissions
│   └── settings.py              # Atomic settings persistence and external storage health checker
├── storage/
│   ├── __init__.py              # Storage package exports
│   ├── models.py                # Job dataclass and JobStatus enum
│   └── database.py              # SQLite DatabaseManager with WAL mode and CRUD operations
├── ui/
│   ├── __init__.py              # UI package exports
│   ├── styles.py                # macOS-native QSS stylesheet (SF Pro typography, macOS colors)
│   ├── drop_zone.py             # Drag-and-drop landing zone widget with visual hover state
│   ├── queue_widget.py          # QueueTableWidget (Filename, Size, Format, Status badges)
│   ├── settings_dialog.py       # External workspace directory selector & health dialog
│   └── main_window.py           # Primary application window integrating all subsystems
├── resources/
│   └── icons/                   # Prepared resource directory
├── tests/
│   ├── test_database.py         # Tests for SQLite initialization, CRUD, restart persistence
│   ├── test_file_validation.py  # Tests for MP4/MOV validation, empty files, source hash integrity
│   └── test_application.py      # Integration tests for UI, drag-and-drop, workspace health, and clean exit
└── docs/
    └── PHASE1_REPORT.md         # Phase 1 documentation and acceptance report
```

* **Files Modified Outside `/Users/filius/TOOLS VG/RotateFlow`:** None. Zero files created or modified outside the dedicated directory.

---

## 3. Environment & Dependencies

* **Python Interpreter:** `/usr/bin/python3` (Python 3.9.6)
* **Virtual Environment:** `/Users/filius/TOOLS VG/RotateFlow/.venv`
* **Installed Packages:**
  * `PySide6 == 6.9.3` (Installed with universal2 wheel for macOS Apple Silicon)
  * `PySide6_Essentials == 6.9.3`
  * `PySide6_Addons == 6.9.3`
  * `shiboken6 == 6.9.3`
  * `pytest == 8.4.2`
* **Installation Mode:** Project-local virtual environment only. No global packages were installed.

---

## 4. UI Implementation

The desktop interface was developed with PySide6 and styled to match modern macOS design conventions:

1. **Header Bar:**
   * Displays "RotateFlow" title and descriptive subtitle.
   * Prominently displays a status badge for Google Photos: `"☁️ Google Photos: Not Connected (Phase 5)"`.
   * Includes a direct shortcut button to "⚙️ Workspace Settings".
2. **Workspace Health Banner:**
   * Dynamic status bar indicating whether the external storage volume is configured, connected, and writable.
   * Displays available disk space (e.g. `💾 External Workspace: /Volumes/ExtDrive • Free: 245.2 GB`).
   * Displays a prominent warning banner with a "Configure..." button if the external drive is disconnected or unconfigured.
3. **Drag-and-Drop Landing Zone:**
   * Visual drop box supporting multiple files dropped simultaneously from Finder or mounted SD cards.
   * Highlights in macOS accent blue (`#0071e3`) on drag enter.
   * Includes a secondary "Browse Files..." button for standard file dialog selection.
4. **Queue Table Widget:**
   * 4 Columns: `Filename`, `Size`, `Format`, `Status`.
   * Status indicated by high-contrast colored badges (`READY`, `PENDING`, `INVALID`).
   * Tooltip shows the full source path while keeping the display clean.
5. **Summary & Controls Bottom Bar:**
   * Real-time statistics: `Total Imported: N | Valid: V | Invalid: I | Pending: P`.
   * "Clear Queue" button with confirmation prompt (clears database records and UI table).
   * "Rotate 90° CCW (Phase 3)" placeholder button (disabled in Phase 1).

---

## 5. Storage & Database Implementation

* **Engine:** SQLite 3.51.0 (via Python `sqlite3`).
* **Location:** Default `~/.rotateflow/rotateflow.db` (configurable for tests and isolated workspaces).
* **PRAGMAs:**
  * `PRAGMA journal_mode=WAL;` (High concurrency and crash resilience).
  * `PRAGMA synchronous=NORMAL;` (Optimal durability on APFS without I/O blocking).
  * `PRAGMA foreign_keys=ON;`
* **Schema:**
  ```sql
  CREATE TABLE IF NOT EXISTS jobs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      original_filename TEXT NOT NULL,
      source_path TEXT NOT NULL UNIQUE,
      file_size INTEGER NOT NULL,
      file_extension TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'PENDING',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
  );
  ```
* **Persistence Guarantee:** Tested and verified that queue items persist across application restarts.

---

## 6. External Storage Implementation

To safeguard the user's internal drive (which has 6.0 GiB available), RotateFlow enforces external storage configuration:

1. **Workspace Health Check:**
   * Validates path existence and confirms it is a directory.
   * Queries free and total disk capacity via `shutil.disk_usage`.
   * Verifies write permissions using a disposable, safe probe file (`.rf_write_test_<uuid>.tmp`).
2. **Drive Disconnection Handling:**
   * Detects when an external drive or SD card is unmounted or removed.
   * Switches the UI banner to an alert state without crashing or throwing unhandled exceptions.
3. **Safety Protection:**
   * Phase 1 performs zero writes to the SD card or source directories.
   * No files are copied or moved during Phase 1.

---

## 7. Verification & Automated Test Results

The test suite was executed via `pytest` inside the `.venv` environment:

```text
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2, pluggy-1.6.0 -- .venv/bin/python3
rootdir: /Users/filius/TOOLS VG/RotateFlow
collected 21 items

tests/test_application.py::test_main_window_renders_and_initializes PASSED [  4%]
tests/test_application.py::test_drag_and_drop_multiple_mp4_and_mov PASSED [  9%]
tests/test_application.py::test_reject_unsupported_files PASSED          [ 14%]
tests/test_application.py::test_duplicate_prevention_in_ui PASSED        [ 19%]
tests/test_application.py::test_external_drive_disconnection_detection PASSED [ 23%]
tests/test_application.py::test_queue_persists_across_restart PASSED     [ 28%]
tests/test_application.py::test_drop_multiple_mov_files PASSED           [ 33%]
tests/test_application.py::test_clear_queue_action PASSED                [ 38%]
tests/test_application.py::test_workspace_directory_selection_and_persistence PASSED [ 42%]
tests/test_application.py::test_clean_application_shutdown PASSED        [ 47%]
tests/test_database.py::test_database_initialization PASSED              [ 52%]
tests/test_database.py::test_insert_and_retrieve_job PASSED              [ 57%]
tests/test_database.py::test_duplicate_prevention PASSED                 [ 61%]
tests/test_database.py::test_update_job_status PASSED                    [ 66%]
tests/test_database.py::test_clear_all_jobs PASSED                       [ 71%]
tests/test_database.py::test_queue_records_survive_application_restart PASSED [ 76%]
tests/test_file_validation.py::test_valid_mp4_and_mov PASSED             [ 80%]
tests/test_file_validation.py::test_unsupported_extensions PASSED        [ 85%]
tests/test_file_validation.py::test_missing_and_empty_files PASSED       [ 90%]
tests/test_file_validation.py::test_batch_validation_and_duplicate_prevention PASSED [ 95%]
tests/test_file_validation.py::test_source_files_never_modified PASSED   [100%]

============================== 21 passed in 0.35s ==============================
```

### Source Integrity Test (`test_source_files_never_modified`)
* Computed SHA-256 hash of source files before validation.
* Executed batch and single validation routines multiple times.
* Computed SHA-256 hash and file timestamps after validation.
* **Result:** Hashes and file modification times remained bit-for-bit identical.

---

## 8. Acceptance Criteria Verification

| Phase 1 Criterion | Verification Method | Status |
| :--- | :--- | :---: |
| Desktop app launches | Ran `main.py` entry point with lifecycle loop |  Passed |
| Drag-and-drop works | Tested drop event handling with synthetic files |  Passed |
| Queue management works | Tested table population, columns, badges, clear queue |  Passed |
| SQLite persistence works | Tested insertion, retrieval, and restart survival |  Passed |
| External workspace selection works | Tested path selection, probe write test, capacity check |  Passed |
| Original files never modified | SHA-256 hash verification before & after |  Passed |
| Zero global configuration changes | Confirmed strict isolation within `.venv` |  Passed |
| All 21 tests pass | Pytest suite completed 21/21 in 0.35s |  Passed |

---

## 9. Known Issues & Remaining Limitations

* **No Video Processing Yet:** In compliance with Phase 1 boundaries, actual video rotation (FFmpeg) and metadata extraction beyond container/extension inspection are not yet implemented. They will be implemented in Phase 2 and Phase 3.
* **Google Photos Upload:** The header badge correctly notes that Google Photos integration will be introduced in Phase 5.
* **Internal Drive Headroom:** Internal storage continues to report 6.0 GiB available. Staging must strictly utilize the external drive configured in Settings.

---

## 10. Recommended Next Phase

Proceed to **Phase 2: Import Engine & Deep Metadata Analysis**:
1. Implement staging copy mechanism to external workspace before processing (safely handling SD card disconnects).
2. Integrate FFprobe / FFmpeg metadata analysis (resolution, codec, duration, frame rate, audio streams, existing rotation metadata).
3. Compute SHA-256 checksums of source and staged files to guarantee bit-level tracking.
4. Implement double-rotation detection algorithms.
