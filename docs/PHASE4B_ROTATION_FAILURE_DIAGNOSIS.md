# ROTATEFLOW — DIAGNOSTIC REPORT
## Rotation Failure Diagnosis on Real Camera Footage (`C0001.MP4`)

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Target Video:** `C0001.MP4` (Sony XAVC S Camera Footage)  
**Source Path:** `/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4`  
**Diagnostic Scope:** Root Cause Analysis of `Failed` Rotation Status  
**Auditor:** Antigravity Autonomous Agent  
**Status:** **DIAGNOSIS COMPLETE (Root Cause Identified with Exact Location)**

---

## 1. Executive Summary

During manual testing of the rotation pipeline on real camera footage imported directly from an SD card (`/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4`), clicking the **Rotate 90° CCW** button resulted in the job transitioning to status **`FAILED`**.

This technical diagnosis confirms:
1. **Original Camera Footage Integrity (100% Intact)**: The source file on the SD card was strictly preserved, unmodified, and uncorrupted (verified via SHA-256 and file timestamps).
2. **Output File Status**: No partial or corrupt output file was written to the processed directory (`processed_path: None`). RotateFlow's atomic error cleanup correctly purged the transient `.tmp` file upon failure.
3. **Root Cause**: The FFmpeg command in `core/rotation_engine.py` uses unconditional `-map 0` with `-c copy`. The Sony camera MP4 contains a proprietary telemetry data stream (`Stream #0:2: Data: none (rtmd / 0x646D7472)`). FFmpeg's MP4 muxer rejects copying unsupported data streams with codec `none`, halting with error code `234` (`EINVAL / Invalid argument`).

---

## 2. Evidence & Inspection Data

### 2.1 SQLite Job Record (Before Queue Clear)
From SQLite database `~/.rotateflow/rotateflow.db`:
```text
Job ID: 1
original_filename:   C0001.MP4
source_path:         /Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4
file_size:           25,172,345 bytes
status:              FAILED
staged_path:         /Users/filius/TEST ROTATE/RotateFlow_Workspace/staging/C0001.MP4
processed_path:      None
rotation_needed:     None
existing_rotation:   None
rotation_confidence: MISSING
error_message:       FFmpeg rotation failed (code 234): 0:0 (copy)
                       Stream #0:1 -> #0:1 (copy)
                       Stream #0:2 -> #0:2 (copy)
                     [mp4 @ 0x138f060e0] Could not find tag for codec none in stream #2, codec not currently supported in container
                     [out#0/mp4 @ 0x600000f00000] Could not write header (incorrect codec parameters ?): Invalid argument
                     Conversion failed!
updated_at:          2026-11-24T14:58:50.219195Z
```

### 2.2 Original Camera File Integrity Check
- **Location:** `/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4`
- **File Size:** `25,172,345` bytes
- **SHA-256 Hash:** `a3d4a602d4116010570b9eda04797a70d5347b5a4c428183fc4b3a51c886f898`
- **Modification Date:** `2026-10-22 20:43:15`
- **Verdict:** **UNTOUCHED & PRESERVED**. RotateFlow's source protection principle held 100%.

### 2.3 Stream Layout of Real Sony Footage (`C0001.MP4`)
FFmpeg probe inspection of the clip revealed:
```text
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from '/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4':
  Metadata:
    major_brand     : XAVC
    minor_version   : 16785407
    compatible_brands: XAVCmp42iso2
    creation_time   : 2026-10-22T13:43:12.000000Z
  Duration: 00:00:11.52, start: 0.000000, bitrate: 17480 kb/s

  Stream #0:0[0x1]: Video: h264 (High) (avc1), 1920x1080 [SAR 1:1 DAR 16:9], 25 fps (default)
  Stream #0:1[0x2]: Audio: pcm_s16be (twos), 48000 Hz, stereo, s16, 1536 kb/s (default)
  Stream #0:2[0x3]: Data: none (rtmd / 0x646D7472), 204 kb/s (default)
      Metadata:
        handler_name    : Timed Metadata Media Handler
        timecode        : 17:47:28:16
```
- **Stream #0:0**: Standard H.264 video.
- **Stream #0:1**: Uncompressed PCM audio (Sony XAVC standard).
- **Stream #0:2**: Sony Real-Time Metadata (`rtmd`), a proprietary data track containing camera gyroscope, lens data, and per-frame telemetry. FFmpeg reports its codec as `Data: none`.

---

## 3. Root Cause Analysis

### 3.1 The Flawed FFmpeg Command
In `core/rotation_engine.py` (lines 217–226):
```python
cmd = [
    ffmpeg_bin,
    "-y",
    "-display_rotation:v:0", str(target_angle),
    "-i", job.staged_path,
    "-map", "0",
    "-c", "copy",
    "-f", muxer_format,
    temp_dest
]
```

### 3.2 Mechanism of Failure
1. **Unfiltered Stream Mapping (`-map 0`)**:
   `-map 0` forces FFmpeg to map **every stream** present in the source container into the target container.
2. **Incompatible Data Stream Copy**:
   When `-c copy` is used alongside `-map 0`, FFmpeg attempts to copy `Stream #0:2` (`Data: none`) into the MP4 muxer.
3. **Muxer Rejection in `libavformat/movenc.c`**:
   The standard ISO MP4 muxer specifications do not have a defined FourCC or codec tag for generic `Data: none` tracks. FFmpeg aborts before writing the header:
   `[mp4 @ ...] Could not find tag for codec none in stream #2, codec not currently supported in container`
   `Could not write header (incorrect codec parameters ?): Invalid argument`
   `Conversion failed!`
4. **Exit Code 234 (`EINVAL`)**:
   FFmpeg exits with code 234.
5. **Job Transition**:
   `RotationEngine` catches the non-zero exit code, immediately removes the empty `.tmp` file, and returns `RotationResult(success=False, error_message=...)`. `PipelineWorker` sets the job status to `FAILED`.

### 3.3 Why Previous Tests Passed
- **Phase 2.3 Tests (`tests/test_real_camera_compatibility.py`)**: Tested only **staging and metadata extraction**. The rotation engine was not executed on real camera files during Phase 2.3.
- **Phase 3 Tests (`tests/test_rotation_engine.py`)**: Used **synthetic test videos** generated via `ffmpeg -f lavfi -i testsrc... -f lavfi -i sine...`. Synthetic videos only have video and audio streams (`Stream #0:0` and `Stream #0:1`), with **zero data tracks**. Therefore, `-map 0` worked on synthetic test files but failed on real Sony camera footage.

---

## 4. Output & Workspace Verification

1. **Processed Directory**:
   - Location: `/Users/filius/TEST ROTATE/RotateFlow_Workspace/processed`
   - File created: **None**
   - No corrupt, partial, or zero-byte files were left behind.
2. **Temporary File Cleanup**:
   - `temp_dest` (`*.processing.*.tmp`) was deleted immediately upon failure by `RotationEngine._safe_remove()`.

---

## 5. Technical Recommendations for Future Remediation

To allow RotateFlow to losslessly rotate camera footage containing proprietary data tracks (Sony `rtmd`, GoPro telemetry, DJI flight logs), the FFmpeg stream mapping must be updated.

### Recommended Solution (Stream-Specific Mapping):
Instead of blanket `-map 0`, map video, audio, and subtitle streams explicitly, or instruct FFmpeg to ignore unhandled data streams:

#### Option A (Best Practice & Standard in Video Engineering):
```python
cmd = [
    ffmpeg_bin,
    "-y",
    "-display_rotation:v:0", str(target_angle),
    "-i", job.staged_path,
    "-map", "0:v",      # Copy all video streams
    "-map", "0:a?",     # Copy all audio streams if present
    "-map", "0:s?",     # Copy all subtitle streams if present
    "-c", "copy",
    "-f", muxer_format,
    temp_dest
]
```
- **Advantage:** Completely container-compliant. Ensures 100% of video, audio, and subtitle streams are preserved bit-exact without re-encoding, while silently omitting non-standard proprietary camera telemetry that MP4 muxers reject and media players / Google Photos cannot read.

#### Option B (Using `-dn` or `-ignore_unknown`):
```python
cmd = [
    ffmpeg_bin,
    "-y",
    "-display_rotation:v:0", str(target_angle),
    "-i", job.staged_path,
    "-map", "0",
    "-dn",              # Disable data streams
    "-c", "copy",
    "-f", muxer_format,
    temp_dest
]
```

---

## 6. Audit Verdict

- **Root Cause Confirmed:** Incompatible proprietary data stream (`rtmd` / `Data: none`) in Sony camera footage causing FFmpeg `-map 0 -c copy` MP4 muxer header failure.
- **Location:** `core/rotation_engine.py` (lines 222–223).
- **Safety Status:** Original source files are 100% safe, untouched, and uncorrupted.
- **Code Status:** Strictly diagnosis only; zero code changes applied.

**Status:** Stopped. Awaiting user review and authorization before proceeding.
