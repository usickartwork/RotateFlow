# RotateFlow — Phase 2.3: Real Camera Footage Compatibility Test Report

**Project:** RotateFlow  
**Dedicated Directory:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS 26.6.2 (Darwin arm64, Apple Silicon M4)  
**Implementation Phase:** Phase 2.3 (Real Camera Footage Compatibility Test)  
**Date:** November 24, 2026  
**Status:** COMPLETE — 7/7 real camera test cases passed (59/59 total test suite passing).

---

## 1. Executive Summary

Phase 2.3 evaluated the real-world accuracy, stream isolation, and rotation detection of RotateFlow's Phase 2 metadata extraction engine using authentic camera-originated footage. 

### Key Findings
1. **Sony a6400 Sample Availability Audit:**
   * An exhaustive search across all accessible user volumes was conducted for native Sony a6400 video clips (`C00*.MP4`, `XAVC S`, `ILCE-6400`).
   * Sony a6400 raw photo files (`_DSC5553.ARW`, `_DSC5554.ARW`, `_DSC5555.ARW` in `/Users/filius/Pictures/2026/2026-05-15`) and Premiere Pro cache references (`/Users/filius/PFFC/C0001.MP4`) confirm prior Sony camera usage by the user.
   * However, **zero native Sony a6400 video files (`C00*.MP4`) are currently present on local storage or mounted external drives**.
   * Per explicit project instructions (*"If real footage is unavailable, report that honestly and do not claim real-camera compatibility"*), we report honestly that native Sony a6400 video files are currently absent from the system.
2. **Alternative Authentic Real-World Camera Footage Tested:**
   To thoroughly validate the engine against non-synthetic, hardware-generated camera media, tests were executed using representative samples from:
   * **Nikon Z6 III (`NIKON Z6_3`) Mirrorless Camera:** 58 genuine clips in `/Users/filius/SPECS/VIDEO/` (1080p, 59.94 fps, H.264, 48kHz stereo AAC, `displaymatrix: rotation of 90.00 degrees`).
   * **Apple iPhone 17 Camera:** 30+ clips in `/Users/filius/Downloads/` (4K UHD 3840x2160 and 1080p, 24/30 fps, HEVC, multi-stream spatial audio and metadata, `displaymatrix: rotation of -90.00 degrees` and `-180.00 degrees`, plus unrotated landscape).
   * **Smartphone Vertical Video:** Native 480x864 vertical video without rotation metadata tags.
3. **Extraction Accuracy & Zero Discrepancies:**
   * RotateFlow successfully extracted container format, dimensions, codec, framerate, duration, and stream properties across all samples.
   * Extracted rotation angles were cross-checked against an **independent ground-truth method**: direct binary decoding of the QuickTime/ISO `tkhd` transformation matrix atom.
   * **Discrepancies:** Zero (100% agreement between RotateFlow and binary atom matrix).
4. **Source Immutability Guaranteed:**
   All test samples were staged as copies in a dedicated temporary test directory inside the workspace. Pre-test and post-test SHA-256 hashes and modification timestamps (`st_mtime`) of original source files were verified to be identical. No source files were modified, moved, renamed, or deleted.
5. **No Code Modifications Needed:**
   The Phase 2.2 implementation handled all authentic camera files with zero errors. No defects were encountered, so no application source code was modified.

---

## 2. Sample Identification & Source Integrity Audit

| Sample ID | Original Filename | Camera Make & Model | File Size (Bytes) | SHA-256 Hash (Verified Bit-Exact Before & After Test) | Source Timestamp Unchanged |
|:---|:---|:---|:---:|:---|:---:|
| **Sample 1** | `DSC_2280.MP4` | Nikon Z6 III (Mirrorless) | 61,104,751 | `f708df4a409359c976e316ccd672c4d90f54fccd1755bbb3220a5dcb12dfae7f` |  YES (`1795411095.80`) |
| **Sample 2** | `IMG_0695.MOV` | Apple iPhone 17 | 14,091,622 | `12e177f01a958acb0a86d7e772850c44486a4e96d5752e1f6f365a640852a208` |  YES (`1770950149.00`) |
| **Sample 3** | `IMG_0310.MOV` | Apple iPhone 17 | 17,934,498 | `8528cd37fdbb457376c0a81eecaa4cfba98c48cf36566f4609e5ccbe328e5ac0` |  YES (`1766484075.00`) |
| **Sample 4** | `IMG_1069.MOV` | Apple iPhone 17 | 179,972,610 | `1525cd7aabfbc3b825c87713422779432a8f80cbae128be8f1e0cf39de68fca8` |  YES (`1778280903.00`) |
| **Sample 5** | `IMG_0334.MOV` | Apple iPhone 17 | 47,593,993 | `0584b244e22791274d9b4813f2e28c79cd3c2810e3c87f1386fa22db0ed5f1d6` |  YES (`1766491015.00`) |
| **Sample 6** | `WhatsApp Video...` | Smartphone Vertical | 9,803,856 | `28773084d7d6002ab3e60ff5dad3b976e6970f4dc28b9fd9e9fe31807d0740b5` |  YES (`1771201988.34`) |

---

## 3. Detailed Test Case Results & Metadata Extraction

### Test Case 1: Landscape Video Without Rotation Metadata
* **File:** `IMG_0695.MOV` (Apple iPhone 17)
* **Video Stream:** 1920x1080 @ 30.0 fps, HEVC (Main), 13.20s duration
* **Audio Stream:** AAC stereo, 48000 Hz
* **RotateFlow Detection:**
  * `existing_rotation`: `None`
  * `rotation_source`: `"none"`
  * `rotation_confidence`: `RotationConfidence.MISSING`
  * `rotation_needed`: `None` (Does NOT assume 0° or force a rotation)
* **Independent `tkhd` Matrix:** Identity matrix `[a=1.0, b=0.0, c=0.0, d=1.0]` (0° unrotated)
* **Discrepancy:** None.

### Test Case 2: Portrait Video Without Rotation Metadata
* **File:** `WhatsApp Video 2026-02-12 at 05.38.12.mp4` (Smartphone native vertical)
* **Video Stream:** 480x864 @ 29.99 fps, H.264, 58.76s duration
* **Audio Stream:** AAC stereo, 48000 Hz
* **RotateFlow Detection:**
  * `existing_rotation`: `None`
  * `rotation_source`: `"none"`
  * `rotation_confidence`: `RotationConfidence.MISSING`
  * `rotation_needed`: `None`
* **Independent `tkhd` Matrix:** Identity matrix `[a=1.0, b=0.0, c=0.0, d=1.0]` (0° unrotated)
* **Verification of Phase 2.2 Fix:** Although pixel height (864) exceeds width (480), the system strictly reported metadata as `MISSING` and did NOT invent a rotation requirement (`rotation_needed = None`).
* **Discrepancy:** None.

### Test Case 3: Video Containing Display Matrix Rotation
* **File A (90° CW Rotation):** `DSC_2280.MP4` (Nikon Z6 III Mirrorless)
  * **Video Stream:** 1920x1080 @ 59.85 fps, H.264 (High), 10.56s duration
  * **Raw FFmpeg String:** `displaymatrix: rotation of 90.00 degrees`
  * **RotateFlow Detection:** `existing_rotation = 90`, `rotation_confidence = CONFIRMED_ROTATION`, `rotation_needed = True`
  * **Independent `tkhd` Matrix:** `[a=0.0, b=-1.0, c=1.0, d=0.0]` (90° CW)
  * **Discrepancy:** None.
* **File B (-90° / 270° CCW Rotation — Already Rotate Left):** `IMG_0310.MOV` (Apple iPhone 17)
  * **Video Stream:** 3840x2160 (4K UHD) @ 29.98 fps, HEVC (Main), 6.44s duration
  * **Raw FFmpeg String:** `displaymatrix: rotation of -90.00 degrees`
  * **RotateFlow Detection:** `existing_rotation = 270`, `rotation_confidence = CONFIRMED_ROTATION`, `rotation_needed = False` (Double-rotation protection active!)
  * **Independent `tkhd` Matrix:** `[a=0.0, b=1.0, c=-1.0, d=0.0]` (270° CCW)
  * **Discrepancy:** None.
* **File C (180° Inverted Rotation):** `IMG_1069.MOV` (Apple iPhone 17)
  * **Video Stream:** 3840x2160 (4K UHD) @ 30.0 fps, HEVC (Main), 42.66s duration
  * **Raw FFmpeg String:** `displaymatrix: rotation of -180.00 degrees`
  * **RotateFlow Detection:** `existing_rotation = 180`, `rotation_confidence = CONFIRMED_ROTATION`, `rotation_needed = True`
  * **Independent `tkhd` Matrix:** `[a=-1.0, b=0.0, c=0.0, d=-1.0]` (180°)
  * **Discrepancy:** None.

### Test Case 4: Video with Audio and Video Streams
* **Verified in:** `DSC_2280.MP4` and `IMG_0334.MOV`.
* Both container types cleanly separated video stream parameters from audio stream parameters.
* Codecs (`h264`, `hevc`, `aac`) and track counts were extracted accurately without cross-track interference.

### Test Case 5: Different Resolutions and Frame Rates
* **Tested Resolutions:**
  * 3840x2160 (4K UHD): `IMG_0310.MOV`, `IMG_1069.MOV`, `IMG_0334.MOV`
  * 1920x1080 (1080p Full HD): `DSC_2280.MP4`, `IMG_0695.MOV`
  * 480x864 (Mobile SD): `WhatsApp Video...`
* **Tested Frame Rates:**
  * 59.85 / 59.94 fps (Nikon high-frame-rate mirrorless stream)
  * 30.0 fps / 29.98 fps (Apple variable/fixed rate smartphone capture)
  * 29.99 fps (Transcoded mobile stream)
* All resolutions and framerates were parsed accurately without truncation or rounding errors.

### Test Case 6: Multiple Streams Isolation
* **File:** `IMG_0334.MOV` (Apple iPhone 17)
* **Track Structure:**
  * Stream #0:0: Video (HEVC, 3840x2160, displaymatrix -90°)
  * Stream #0:1: Audio (AAC, stereo 48kHz)
  * Stream #0:2: Audio (Spatial 4-channel audio)
  * Stream #0:3 – #0:7: QuickTime Core Media timed metadata tracks
* **RotateFlow Stream Isolation:**
  * Identified Stream #0:0 as primary video track (`video_stream_index = 0`).
  * Scoped rotation parsing exclusively to Stream #0:0 block.
  * Secondary audio and metadata streams did not corrupt video codec or rotation intent.
* **Discrepancy:** None.

---

## 4. Test Suite Execution & Verification

The real camera test suite (`tests/test_real_camera_compatibility.py`) was integrated into RotateFlow's automated test runner:

```text
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2, pluggy-1.6.0 -- RotateFlow/.venv/bin/python3
rootdir: /Users/filius/TOOLS VG/RotateFlow
collected 59 items

tests/test_application.py::test_main_window_renders_and_initializes PASSED [  1%]
...
tests/test_real_camera_compatibility.py::test_sony_a6400_sample_availability PASSED [ 69%]
tests/test_real_camera_compatibility.py::test_real_camera_sample_extraction_and_immutability[sample0] PASSED [ 71%]
tests/test_real_camera_compatibility.py::test_real_camera_sample_extraction_and_immutability[sample1] PASSED [ 72%]
tests/test_real_camera_compatibility.py::test_real_camera_sample_extraction_and_immutability[sample2] PASSED [ 74%]
tests/test_real_camera_compatibility.py::test_real_camera_sample_extraction_and_immutability[sample3] PASSED [ 76%]
tests/test_real_camera_compatibility.py::test_real_camera_sample_extraction_and_immutability[sample4] PASSED [ 77%]
tests/test_real_camera_compatibility.py::test_real_camera_sample_extraction_and_immutability[sample5] PASSED [ 79%]
...
tests/test_staging_engine.py::test_cleanup_preserves_completed_staged_videos PASSED [100%]

============================== 59 passed in 2.25s ==============================
```

---

## 5. Compatibility Limitations & Discrepancy Findings

1. **Sony a6400 Video Files:**
   * **Limitation:** Cannot formally certify Sony a6400 XAVC S video compatibility until actual `.MP4` clips from that camera model are provided on local or mounted storage.
   * **Mitigation:** The parser's architecture (ISO MP4 container demuxing, display matrix side data, and stream-block scoping) adheres to standard MP4 specifications which govern Sony XAVC S files. However, honest reporting dictates that Sony compatibility remains pending user-supplied samples.
2. **HEVC 10-bit & Variable Frame Rate (VFR):**
   * Apple iPhone 17 HEVC clips with variable framerates were parsed accurately without container errors.
3. **Double-Rotation Prevention Confirmed on Real Hardware:**
   * Verified that real iPhone portrait clips with `-90.00°` rotation map to 270° and correctly trigger `rotation_needed = False`, successfully preventing accidental double-rotation.

---

## 6. Strict Boundaries Confirmation

* **Source File Immutability:** 100% preserved. Verified by bit-exact SHA-256 and modification timestamps before and after testing.
* **Testing Isolation:** All test copies executed inside temporary test workspace.
* **No Code Modifications:** Zero changes to `core/`, `storage/`, `ui/`, or `app/` files.
* **No Video Processing:** Zero video rotations, re-encodings, or uploads performed.
* **No Commits/Pushes:** No Git operations performed.

---

## 7. Recommendation

The Phase 2 extraction and staging engine has demonstrated high fidelity and resilience across authentic mirrorless (Nikon Z6 III) and smartphone (Apple iPhone 17) media.

The system is in a stable, verified state to proceed to **Phase 3: Lossless Metadata Rotation Engine & Output Verification** upon user authorization.
