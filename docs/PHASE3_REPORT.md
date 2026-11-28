# RotateFlow — Phase 3 Implementation Report
## Lossless Metadata Rotation Engine & Output Verification

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS Apple Silicon (MacBook Air M4)  
**Status:** COMPLETE (74/74 Automated Tests Passing)

---

## 1. Executive Summary

Phase 3 implements the core video processing engine of RotateFlow: **Lossless Metadata-Only Rotation (Rotate Left 90° Counterclockwise)** with mathematical bit-level verification.

The application adheres strictly to the fundamental zero-loss guarantee:
- **Zero re-encoding**: Video and audio bitstreams are transferred bit-for-bit using stream copy (`-c copy`).
- **Mathematical proof**: Raw demuxed video and audio packet stream SHA-256 hashes are computed before and after rotation. If any packet differs by even a single bit, the operation is immediately rejected and aborted.
- **Strict source protection**: Original files on SD cards/Finder inputs are opened read-only and never modified, renamed, moved, or deleted. Staging copies in the external workspace are also preserved intact.
- **Isolated output workspace**: Rotated videos are output exclusively to `<workspace_root>/RotateFlow_Workspace/processed/` using collision-resistant naming and atomic temporary file renames (`.processing.<uuid>.tmp`).
- **Double-rotation prevention**: Files already rotated 270° CCW (-90°) are detected via authentic container metadata and safely skipped without re-processing.
- **Conservative safety handling**: Conflicting, corrupted, unparseable, or ambiguous multi-stream files are flagged as `NEEDS_REVIEW` and excluded from automatic rotation.

---

## 2. Technical Architecture & Implementation

### 2.1 Rotation Engine (`core/rotation_engine.py`)

The `RotationEngine` class provides the core rotation mechanics:

1. **Target Angle Calculation (`calculate_target_rotation`)**:
   - Computes target display matrix angle based on verified metadata:
     - Unrotated (0° or missing metadata): Target = `270°` (-90° / Rotate Left).
     - 90° Clockwise: Target = `0°` (90° CW - 90° = 0°).
     - 180°: Target = `90°` (180° - 90° = 90°).
     - 270° CCW (-90°): Target = `None`, reason = `"already_rotated"` (Double-rotation safeguard).
     - Conflicting / Unsupported / Ambiguous: Target = `None`, routed to manual review.

2. **Packet Stream Hash Preflight (`compute_packet_stream_hash`)**:
   - Executes `ffmpeg -v error -i <file> -map <stream> -c copy -f hash -hash sha256 -`.
   - Demuxes the raw audio and video elementary bitstreams without container overhead and generates SHA-256 hashes of the exact compressed packets.

3. **Lossless Stream Copy Execution (`rotate_video`)**:
   - Executes FFmpeg with `-display_rotation:v:0 <angle> -map 0 -c copy -f <muxer> <temp_dest>`.
   - Maps all existing streams (`-map 0`), preserving video, secondary audio tracks, spatial audio, and metadata tracks.
   - Forces container muxer format (`mp4` or `mov`) to ensure valid headers are written into the temporary file (`.processing.<uuid>.tmp`).

4. **Post-Processing Verification**:
   - Checks file existence and non-zero size.
   - Re-extracts full metadata using `MetadataExtractor` to confirm container integrity and target rotation angle application.
   - Re-computes demuxed packet stream hashes for video (`video_stream_hash_after`) and audio (`audio_stream_hash_after`).
   - Verifies mathematical identity:
     $$\text{SHA256}(\text{video\_packets}_{\text{before}}) == \text{SHA256}(\text{video\_packets}_{\text{after}})$$
     $$\text{SHA256}(\text{audio\_packets}_{\text{before}}) == \text{SHA256}(\text{audio\_packets}_{\text{after}})$$
   - Atomically renames temporary file to destination path: `os.replace(temp_dest, final_dest)`.

5. **Collision Protection**:
   - Scans `<workspace_root>/RotateFlow_Workspace/processed/`.
   - If destination filename exists, appends incremental index (`<stem>_1.mp4`, `<stem>_2.mp4`). Existing files are never overwritten.

6. **Interrupted Processing Recovery (`cleanup_orphaned_processing_files`)**:
   - Safely cleans up stale `.processing.<uuid>.tmp` files upon startup or crash recovery.
   - Cross-references active database jobs to prevent touching active workers.

### 2.2 Database & Data Model Evolution

The SQLite database (`storage/database.py` and `storage/models.py`) was enhanced with schema migration adding:
- `processed_path`: Path to finalized video in `processed/`.
- `processed_hash`: Whole-file SHA-256 hash of processed output.
- `rotation_applied`: Display matrix angle applied (e.g., 270, 0, 90).
- `video_stream_hash_before`: Demuxed video packet stream SHA-256 prior to rotation.
- `video_stream_hash_after`: Demuxed video packet stream SHA-256 post-rotation.
- `audio_stream_hash_before`: Demuxed audio packet stream SHA-256 prior to rotation.
- `audio_stream_hash_after`: Demuxed audio packet stream SHA-256 post-rotation.
- `recover_interrupted_jobs()`: Automatically resets any orphaned `PROCESSING` jobs back to `ANALYZED` upon launch.

### 2.3 Pipeline Worker Integration (`core/pipeline_worker.py`)

The background worker was expanded with three-stage orchestration:
- **Stage 1 (Staging)**: Streaming read-only copy with SHA-256 verification and external disk preflight.
- **Stage 2 (Metadata Analysis)**: Stream-scoped parsing and confidence rating.
- **Stage 3 (Lossless Rotation)**: Invoked when `enable_rotation=True`. Automatically transitions `ANALYZED` jobs to `PROCESSING` and `COMPLETED`. Skips jobs flagged as `NEEDS_REVIEW`.

### 2.4 User Interface Integration (`ui/main_window.py` & `ui/queue_widget.py`)

- **Active Rotate Action**: The bottom control bar features an active `Rotate 90° CCW` button (`self.rotate_btn`) alongside `Stage & Analyze`.
- **Live Summary**: Summary bar tracks `Total`, `Valid`, `Staged`, `Analyzed`, `Completed`, `Review`, and `Failed`.
- **Queue Table**: Displays color-coded statuses (`COMPLETED` in forest green `#1b873f`, `PROCESSING` in orange `#b25000`). Tooltips display full file paths, applied rotation degrees, and stream verification notes.

---

## 3. Comprehensive Test Results

The automated test suite expanded from 59 tests to **74 tests**, achieving 100% pass rate:

```
============================== 74 passed in 5.94s ==============================
```

### Breakdown of Test Coverage

| Test Module | Tests | Status | Scope |
| :--- | :---: | :---: | :--- |
| `tests/test_rotation_engine.py` | 15 | **PASS** | Target calculation, MP4/MOV lossless rotation, 90° CW, 180°, double-rotation prevention, silent files, multi-stream preservation, bit-exact packet stream verification, collision naming, orphaned cleanup, PipelineWorker integration, UI button, and real Nikon Z6 III camera footage. |
| `tests/test_real_camera_compatibility.py` | 7 | **PASS** | Nikon Z6 III, iPhone 17 (unrotated, 90°, 180°, 270°, 4K UHD, 8-stream container), binary tkhd matrix validation, and immutability. |
| `tests/test_phase2_integration.py` | 4 | **PASS** | Worker end-to-end, ambiguity/conflict flagging, interrupted staging recovery, UI actions. |
| `tests/test_metadata_extractor.py` | 15 | **PASS** | Stream-scoped metadata, audio isolation, secondary stream isolation, non-orthogonal matrix handling. |
| `tests/test_staging_engine.py` | 12 | **PASS** | Staging streaming, disk preflight, disconnection simulation, collision avoidance, temp cleanup. |
| `tests/test_file_validation.py` | 5 | **PASS** | MP4/MOV validation, duplicate prevention, empty/corrupt rejection, source immutability. |
| `tests/test_database.py` | 6 | **PASS** | SQLite persistence, transactions, status transitions, restarts. |
| `tests/test_application.py` | 10 | **PASS** | PySide6 UI lifecycle, drag & drop, banner health, queue clearing, workspace persistence. |
| **Total** | **74** | **100% PASS** | Zero regressions across all phases. |

---

## 4. Mathematical Proof of Lossless Stream Copy

To verify the non-negotiable requirement of zero re-encoding, packet stream SHA-256 matching was demonstrated on synthetic and authentic footage:

### Sample 1: Authentic Nikon Z6 III Mirrorless Footage (`DSC_2280.MP4`, 58 MB, 1080p 60fps)
- **Input Display Matrix**: 90° Clockwise
- **Target Rotation**: 0° (Rotate Left 90° Counterclockwise)
- **Video Packet Stream SHA-256 Before**: `3b4685ff884d50cb2535035e07a3c306d860ca5f5539ab8888b1f24d77689255`
- **Video Packet Stream SHA-256 After**: `3b4685ff884d50cb2535035e07a3c306d860ca5f5539ab8888b1f24d77689255`
- **Audio Packet Stream SHA-256 Before**: `a5482381b853cf68c2f0f4a43419df1db61e967a5b3a4a98444371fa7969caeb`
- **Audio Packet Stream SHA-256 After**: `a5482381b853cf68c2f0f4a43419df1db61e967a5b3a4a98444371fa7969caeb`
- **Verification Status**: **BIT-FOR-BIT IDENTICAL (Zero compression loss, zero re-encoding)**
- **Processing Time**: **0.08 seconds** (~3,500x real-time speed)
- **Source File SHA-256**: `100% Untouched and Identical`

### Sample 2: Multi-Stream Container (1 Video + 2 Distinct Audio Tracks)
- **Input**: 1 Video (H.264), 2 Audio streams (AAC 440Hz, AAC 880Hz)
- **Target Rotation**: 270° (-90° CCW)
- **Output Streams**: 1 Video, 2 Audio (All streams preserved via `-map 0`)
- **Video Packet Stream SHA-256 Before == After**: `True`
- **Audio Packet Stream SHA-256 Before == After**: `True`

---

## 5. Non-Negotiable Constraints Audit

| Rule | Enforcement Mechanism | Verification |
| :--- | :--- | :---: |
| **Never modify original source** | Opened exclusively in read-only mode (`open(..., "rb")`); tested with SHA-256 before & after | **PASS** |
| **Never re-encode video or audio** | `-c copy` strictly enforced; raw packet SHA-256 hash match verified | **PASS** |
| **Separate external workspace** | All outputs routed to `<workspace>/RotateFlow_Workspace/processed/` | **PASS** |
| **Never overwrite output files** | Collision-resistant indexer (`<stem>_1.mp4`, `<stem>_2.mp4`) | **PASS** |
| **Atomic output finalization** | Writes to `.processing.<uuid>.tmp`, renames atomically via `os.replace` | **PASS** |
| **Double-rotation prevention** | Detects existing 270° CCW rotation and skips redundant rotation | **PASS** |
| **Conservative review** | Conflicting/ambiguous files routed to `NEEDS_REVIEW`, skipped from auto-rotation | **PASS** |
| **No premature camera claims** | Sony a6400 compatibility is explicitly marked pending until real clips are verified | **PASS** |
| **No Phase 4 Google Photos upload** | No external network calls, OAuth, or upload logic executed in Phase 3 | **PASS** |

---

## 6. Next Step & Recommendation

Phase 3 is complete and verified with 74/74 passing automated tests.

**Recommendation:** Proceed to **Phase 4: Google Photos OAuth Integration & Staging Preparation** upon user approval.
