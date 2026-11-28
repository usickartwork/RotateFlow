# RotateFlow — Phase 2.1: Metadata Reliability & Staging Integrity Audit (READ-ONLY)

**Project:** RotateFlow  
**Dedicated Directory:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS 26.6.2 (Darwin arm64, Apple Silicon M4)  
**Date:** November 24, 2026  
**Audit Scope:** Technical inspection of metadata extraction, rotation detection, staging integrity, test coverage, and Phase 3 readiness.  
**Mode:** Strictly READ-ONLY (No code, database, dependency, or system modifications).

---

## 1. Executive Summary

This audit assesses the technical robustness and reliability of Phase 2 implementations prior to Phase 3 approval. 

### Key Findings
1. **Metadata Extraction:** `ffprobe` is **not present** on the host system. All metadata extraction is currently performed exclusively by invoking `ffmpeg -i <file>` and parsing its human-readable `stderr` using regular expressions. While functional for standard streams, regex parsing of unstructured stderr lacks the deterministic schema guarantees of JSON-based FFprobe and presents edge-case risks (e.g. unhandled multi-stream metadata attribution, and silent defaulting to 0° on parse failures).
2. **Rotation Detection & Heuristic Violation:** The implementation correctly models FFmpeg's sign convention (`displaymatrix: rotation of -90.00 degrees` maps to 270° / Rotate Left). However, lines 357–363 of `core/metadata_extractor.py` violate the explicit project directive by inferring rotation intent from pixel dimensions (`if height > width: rotation_needed = False`).
3. **Staging Engine Integrity:** Staging in `core/staging_engine.py` is robust and strictly non-destructive. Source files are opened read-only, streaming chunks are verified via SHA-256 before finalization, `fsync` is enforced, source tampering mid-stream is detected, and interrupted jobs are recovered safely on application restart. One minor edge case was identified: orphaned `.staging.*.tmp` files from abrupt process termination (`SIGKILL`) lack an automatic startup garbage-collection pass.
4. **Test Suite Coverage:** All 40 automated tests execute and pass in 1.23 seconds. However, **100% of video fixtures are synthetic streams** generated via FFmpeg `lavfi` filters. Zero real-world camera-originated footage samples (iPhone, Sony, Canon, GoPro, DJI) have been tested yet.
5. **Readiness Recommendation:** **Category B: Ready after specific corrections.** (Corrections must be made before proceeding with actual video rotation in Phase 3).

---

## 2. Metadata Extraction Audit

*File inspected:* [`core/metadata_extractor.py`](file:///Users/filius/TOOLS%20VG/RotateFlow/core/metadata_extractor.py)  
*Documentation inspected:* [`docs/PHASE2_REPORT.md`](file:///Users/filius/TOOLS%20VG/RotateFlow/docs/PHASE2_REPORT.md)

### 2.1 Execution Mechanism & Absence of FFprobe
* Lines 60–69 search for an `ffprobe` executable via `shutil.which("ffprobe")` and `~/.local/bin/ffprobe`.
* Because `ffprobe` does not exist on this machine (the existing FFmpeg at `~/.local/bin/ffmpeg` is a standalone binary from `imageio_ffmpeg`), `find_ffprobe()` returns `None`.
* Consequently, `_extract_via_ffprobe` is **never executed**. All metadata extraction is performed by `_extract_via_ffmpeg` (lines 117–221).
* **Finding:** Phase 2 report claimed "FFprobe fallback", but in reality the application is operating 100% on the FFmpeg stderr parsing engine.

### 2.2 Parsing FFmpeg Stderr Output
* The extractor runs `cmd = [ffmpeg_bin, "-i", file_path]` without output parameters.
* FFmpeg prints stream information to `stderr` and exits with return code 1.
* The extractor intercepts `stderr = res.stderr` and applies Python regular expressions:
  * Container format: `re.search(r"Input #0,\s*([^,\n]+)", stderr)`
  * Duration: `re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", stderr)`
  * Bitrate: `re.search(r"bitrate:\s*(\d+)\s*kb/s", stderr)`
  * Creation time: `re.search(r"creation_time\s*:\s*([^\n\r]+)", stderr)`
  * Streams: `re.finditer(r"Stream #0:(\d+)(?:\[0x\w+\])?(?:\([^)]*\))?:\s*(Video|Audio):\s*([^\n]+)", stderr)`

### 2.3 Display Matrix & Legacy Tag Detection
* **Display Matrix:**
  ```python
  m_dm = re.search(r"displaymatrix:\s*rotation of\s*([-\d.]+)\s*degrees", stderr)
  if m_dm:
      meta.display_matrix_rotation = int(float(m_dm.group(1)))
  ```
* **Legacy Rotation Tag:**
  ```python
  m_rot = re.search(r"rotate\s*:\s*([-\d]+)", stderr)
  if m_rot:
      meta.metadata_tag_rotation = int(m_rot.group(1))
  ```

### 2.4 Handling Multiple Video Streams
* In lines 153–168, all video streams are identified and stored in a list `video_streams`.
* The extractor takes only the first video stream: `v_idx, v_desc = video_streams[0]`.
* **Defect Identified:** The rotation regex searches (`m_dm` and `m_rot`) are executed globally across the entire `stderr` string. If a file contains multiple video tracks (e.g. primary video stream #0:0 plus embedded cover art/thumbnail stream #0:1 with distinct or absent rotation), the global regex does not bind the rotation metadata to stream #0:0. In contrast, `_parse_probe_data` (the FFprobe JSON parser) properly binds side data to specific stream objects.

### 2.5 Conflicting Metadata Handling
* Lines 324–334 check if both `display_matrix_rotation` and `metadata_tag_rotation` exist:
  ```python
  if norm_dm is not None and norm_tag is not None:
      if norm_dm != norm_tag:
          meta.rotation_source = "conflicting"
          meta.rotation_needed = False
          meta.error_message = (
              f"Conflicting rotation metadata: display matrix specifies {norm_dm}°, "
              f"while metadata tag specifies {norm_tag}°. Manual review required."
          )
          return
  ```
* If normalized angles differ, it correctly flags `rotation_source = "conflicting"` and records an error message. In `PipelineWorker`, this transitions the job status to `NEEDS_REVIEW`.

### 2.6 Missing vs. Failed Extraction & False 0° Risk
* **Critical Vulnerability:** Lines 344–346 specify:
  ```python
  else:
      meta.existing_rotation = 0
      meta.rotation_source = "none"
  ```
* If `dm_rot` is `None` and `tag_rot` is `None`, the parser silently defaults `existing_rotation` to `0` and `rotation_source` to `"none"`.
* **Can malformed or incomplete metadata produce a false zero-degree result?**
  **YES.** If FFmpeg prints rotation metadata in a format not captured by the regex (e.g. localized strings, formatting differences across FFmpeg releases, or multiline display matrix structures), `dm_rot` and `tag_rot` remain `None`. The system will treat the file as having 0° rotation and proceed to rotate an already-rotated video, causing double-rotation.
* **Correction Required:** The parser must explicitly track whether rotation metadata inspection was conclusively verified vs. unparsed, and provide structured fallback validation.

---

## 3. Rotation Detection & Sign Convention Audit

*File inspected:* [`core/metadata_extractor.py`](file:///Users/filius/TOOLS%20VG/RotateFlow/core/metadata_extractor.py) (lines 297–365)

### 3.1 Angle Normalization & Orthogonality
* Angles are normalized via `_normalize_angle(angle)`: `(angle % 360 + 360) % 360`.
* Multiples of 90 are verified:
  ```python
  for r in [dm_rot, tag_rot]:
      if r is not None and (r % 90 != 0):
          meta.existing_rotation = r
          meta.rotation_source = "invalid"
          meta.rotation_needed = False
          meta.error_message = f"Invalid non-orthogonal rotation angle: {r}°"
          return
  ```
  Non-orthogonal values (e.g. 45°) are safely rejected and flagged `invalid`.

### 3.2 FFmpeg Sign Convention vs. Rotate Left 90°
During live testing on this host, the FFmpeg sign convention was audited:
* When `-display_rotation:v:0 90` is set: FFmpeg reports `displaymatrix: rotation of 90.00 degrees` (represents **90° Clockwise**).
* When `-display_rotation:v:0 270` is set: FFmpeg reports `displaymatrix: rotation of -90.00 degrees` (represents **90° Counterclockwise / Rotate Left**).
* `_normalize_angle(-90)` yields `270`.
* Therefore:
  * `0°`: Unrotated landscape/portrait.
  * `90°`: Clockwise rotation.
  * `180°`: Inverted / upside-down.
  * `270°` (or `-90°`): Counterclockwise rotation (Rotate Left).

### 3.3 Target Double-Rotation Rule
* Line 349:
  ```python
  if meta.existing_rotation == 270:
      meta.rotation_needed = False
  ```
  If a video already carries a `-90°` / `270°` rotation matrix, `rotation_needed` is set to `False`. This successfully prevents double-rotation for already-rotated files.

### 3.4 Dimension Heuristic Violation
* Lines 357–363 contain the following logic:
  ```python
  if meta.width and meta.height and meta.width > meta.height:
      meta.rotation_needed = True
  elif meta.width and meta.height and meta.height > meta.width:
      meta.rotation_needed = False
  ```
* **Violation of User Directive:** The user explicitly instructed:
  > *"Do not infer rotation requirements from portrait or landscape dimensions."*
* **Why this is problematic:**
  * A video recorded in 1080×1920 (portrait dimensions) on a sideways rig or camera whose sensor was held horizontally might still require a 90° CCW rotation.
  * Under the current code, any video with `height > width` and no metadata is silently marked `rotation_needed = False`, overriding the user's explicit command to Rotate Left.
* **Correction Required:** Remove dimension-based inferences for rotation necessity. If rotation is requested by the user, dimension must not override the operation unless an explicit user review setting or orientation policy is configured.

---

## 4. Staging Integrity Audit

*File inspected:* [`core/staging_engine.py`](file:///Users/filius/TOOLS%20VG/RotateFlow/core/staging_engine.py)

### 4.1 Source Immutability
* Source files are opened in mode `"rb"` (read-only binary) at line 177:
  `with open(src_path, "rb") as f_src, open(temp_dest, "wb") as f_dst:`
* No modifying, moving, renaming, or deleting functions are ever called on `src_path`.
* Pre-copy stat (`initial_stat = os.stat(src_path)`) and post-copy stat (`final_src_stat = os.stat(src_path)`) verify that `st_size` and `st_mtime` are bit-for-bit unchanged.
* Verified safe.

### 4.2 Destination Protection & Collision Avoidance
* Lines 151–170 check `if os.path.exists(final_dest)`:
  * If the destination file already exists and has identical size and matching SHA-256 hash, staging succeeds immediately without re-copying (idempotent duplicate detection).
  * If destination file exists but has different contents, it appends a short UUID (`f"{stem}_{uuid.uuid4().hex[:8]}{ext}"`) to prevent overwriting existing files.
* **Potential TOCTOU Edge Case:** `os.replace(temp_dest, final_dest)` at line 231 performs an atomic rename. On POSIX filesystems, if a file at `final_dest` is created between line 151 and line 231 by another thread, `os.replace` would overwrite it. In single-worker desktop usage this window is negligible, but wrapping the destination selection in an exclusive lock or atomic link check is recommended for absolute safety.

### 4.3 Streaming & Checksum Integrity
* Copies are executed in 1 MB (`CHUNK_SIZE = 1048576`) streaming chunks.
* `src_hasher.update(chunk)` computes SHA-256 incrementally without loading files into RAM.
* `f_dst.flush()` and `os.fsync(f_dst.fileno())` are invoked to flush hardware buffers to the external drive before verification.
* `temp_dest` is read back independently via `_compute_file_sha256` to confirm `source_digest == staged_digest`.
* File size is verified: `temp_size == initial_stat.st_size`.

### 4.4 Mid-Stream Modification Detection
* Line 188 includes an inline safeguard:
  `if bytes_copied > initial_stat.st_size:` aborts immediately if the source file is growing during copy.
* Post-copy check compares `final_src_stat.st_mtime == initial_stat.st_mtime`.

### 4.5 External Drive Disconnection & Crash Recovery
* All filesystem I/O is enclosed in `try ... except (OSError, PermissionError)`.
* If a drive is pulled mid-copy, the exception is caught, `_safe_remove(temp_dest)` is called, and `StagingResult(success=False, error_message=...)` is returned.
* Database updates: `job.status` is set to `STAGING` before copying starts. If the app terminates abruptly, `recover_interrupted_jobs()` on startup resets any `STAGING` job back to `PENDING`. No partial file is ever marked `STAGED`.

### 4.6 Orphaned Temporary File Garbage Collection
* In abrupt termination scenarios (`SIGKILL`, system power loss), a `.staging.<uuid>.tmp` file may remain on the external volume.
* **Finding:** While the app safely ignores these files, there is currently no startup cleanup pass to delete stale `.staging.*.tmp` files older than 24 hours.

---

## 5. Test Coverage Audit

*Files inspected:* All files in `tests/`

| Test Category | Target Module | Methodology | Assessment |
| :--- | :--- | :--- | :--- |
| **Source Immutability** | `test_file_validation.py`, `test_staging_engine.py` | Computes SHA-256 & stat before/after import & staging |  High Fidelity |
| **Streaming Staging** | `test_staging_engine.py` | 4 MB synthetic chunked streaming, progress callbacks |  High Fidelity |
| **Tampering Detection** | `test_staging_engine.py` | Mutates source file during staging progress callback |  High Fidelity |
| **Storage Preflight** | `test_staging_engine.py` | Mocked `shutil.disk_usage` with insufficient free bytes | ⚠️ Mocked Only |
| **Drive Disconnect** | `test_staging_engine.py` | Points to non-existent `/Volumes/...` mount point | ⚠️ Path Simulation |
| **Metadata Extraction** | `test_metadata_extractor.py` | Synthetic FFmpeg lavfi streams (`testsrc`, `sine`) | ⚠️ Synthetic Only |
| **Display Matrix Rotation** | `test_metadata_extractor.py` | FFmpeg remux with `-display_rotation:v:0 270` | ⚠️ Synthetic Only |
| **Conflict & Non-Orthogonal** | `test_metadata_extractor.py` | Direct `MediaMetadata` dataclass assertions | ⚠️ Unit Mock |
| **Pipeline & Recovery** | `test_phase2_integration.py` | Multi-clip background worker, restart state recovery |  High Fidelity |

### Critical Gaps in Current Test Suite
1. **Zero Real Camera Footage:** All media tests utilize synthetic FFmpeg `testsrc` streams. No actual clips from iPhones, Android devices, GoPros, Sony, or Canon cameras have been tested. Real camera files frequently contain custom container atoms, multi-channel audio (5.1/stereo tracks), variable frame rates (VFR), and proprietary metadata tracks.
2. **Missing Multi-Stream Video Tests:** No test covers MP4/MOV files with multiple video streams (e.g. video + embedded cover art / poster image stream).
3. **Missing Hardware Disconnect Test:** Storage disconnection is tested using an invalid path string rather than an active file descriptor severed mid-write.

---

## 6. Phase 3 Readiness Assessment

### 6.1 Readiness Checklist

| Evaluation Area | Status | Comments |
| :--- | :---: | :--- |
| **Source Video Protection** |  PASS | Read-only access, bit-exact hash verification, immutability proven. |
| **Staging Safety & Preflight** |  PASS | Atomic streaming copy, destination collision protection, disk headroom check. |
| **Crash Recovery** |  PASS | SQLite WAL mode, atomic status transitions, restart recovery. |
| **Sign Convention Understanding** |  PASS | Confirmed FFmpeg `-90.00°` = 270° = Rotate Left CCW. |
| **Dimension Heuristic Removal** | ❌ FAIL | Must remove `if height > width: rotation_needed = False`. |
| **Metadata Scoping & Stream Isolation** | ⚠️ WARN | Global regex in stderr can misattribute rotation if multiple video streams exist. |
| **Distinguishing Missing vs Failed Metadata** | ⚠️ WARN | Unparsed rotation metadata currently defaults silently to 0°. |
| **FFprobe Availability** | ℹ️ INFO | Operating exclusively on FFmpeg stderr fallback; no native JSON ffprobe. |

### 6.2 Overall Recommendation

### **Category B: Ready after specific corrections.**

Phase 2 provides a solid, safe, and non-destructive foundation. However, before proceeding to **Phase 3 (Rotation Engine)**, the following specific corrections should be implemented:

1. **Remove Dimension-Based Rotation Inference:**
   Eliminate lines 357–363 in `core/metadata_extractor.py` so the system never assumes a vertical/portrait video does not require rotation. Rotation necessity must strictly reflect user intent and rotation metadata.
2. **Strengthen Stream-Scoped Rotation Parsing:**
   Update the regex parser in `_extract_via_ffmpeg` to ensure `displaymatrix` and `rotate` tags are extracted exclusively from the primary video stream block (`Stream #0:0`), rather than scanning the entire stderr output globally.
3. **Prevent False 0° Defaults:**
   Introduce an explicit state for rotation detection (e.g. `ROTATION_DETECTED`, `NO_ROTATION_METADATA_PRESENT`, `EXTRACTION_UNCERTAIN`) so that unparseable metadata is not silently treated as a confirmed 0° unrotated file.
4. **Add Startup Cleanup for Staging Temp Files:**
   Implement an automated scan in `StagingEngine` to purge orphaned `.staging.*.tmp` files left behind by unexpected crashes or hard reboots.

---

## 7. Strict Boundaries Confirmation

* **No code was modified during this audit.**
* **No dependencies were installed.**
* **No FFmpeg binaries were downloaded.**
* **No rotation processing was performed.**
* **Zero changes were made outside `/Users/filius/TOOLS VG/RotateFlow`.**
* **Work is stopped awaiting user instructions.**
