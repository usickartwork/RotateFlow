# ROTATEFLOW — PHASE 4B.1.1 REPORT
## Fix Sony MP4 Proprietary Data Stream Rotation Failure

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS Apple Silicon (MacBook Air M4)  
**Target File Tested:** `C0001.MP4` (Sony a6400 XAVC S Footage on SD Card)  
**Status:** **RESOLVED & VERIFIED (94/94 Automated Tests Passing)**

---

## 1. Executive Summary

Phase 4B.1.1 resolves the FFmpeg rotation failure encountered when processing real Sony camera footage (XAVC S MP4). 

### Problem Summary:
In Sony camera footage (`C0001.MP4`), three streams exist in the container:
- `Stream #0:0`: Video `h264` (1080p, 25 fps)
- `Stream #0:1`: Audio `pcm_s16be` (stereo uncompressed 48 kHz)
- `Stream #0:2`: Data `none` (`rtmd / 0x646D7472` — Sony Real-Time Metadata / gyro & lens telemetry)

The prior implementation in `core/rotation_engine.py` used `-map 0 -c copy`. When encountering non-standard proprietary data streams (`Data: none`), the standard FFmpeg MP4 muxer aborted with:
`[mp4 @ 0x138f060e0] Could not find tag for codec none in stream #2, codec not currently supported in container` (Exit code 234 / `EINVAL`).

### Remediation & Verification:
1. **Explicit Media Stream Mapping**: Updated stream mapping from blanket `-map 0` to explicit media stream specifiers: `-map 0:v`, `-map 0:a?`, `-map 0:s?`.
2. **Audio Compatibility Verified (`pcm_s16be`)**: Verified that Sony's uncompressed PCM audio (`pcm_s16be`) copies bit-for-bit without re-encoding into the MP4 container via the standard ISO FourCC `ipcm`.
3. **Bit-Exact Lossless Proof**: Video and audio packet stream hashes (`v_hash` and `a_hash`) matched bit-for-bit before and after processing (`Video hashes match: True`, `Audio hashes match: True`). Zero re-encoding occurred.
4. **Data Stream Exclusion Tracking & Warnings**: Added detection of proprietary data tracks in `MetadataExtractor` (`data_stream_count`) and populated `warning_message` and `excluded_data_streams` on `RotationResult` and `Job.error_message`.
5. **Source Immutability**: The original camera footage on `/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4` remained 100% untouched and byte-identical (verified via SHA-256 and timestamps).
6. **Full Regression Suite**: All 94 automated tests passed (100% pass rate).

---

## 2. Root Cause & Exact Fix

### 2.1 Root Cause
FFmpeg's MP4 muxer (`libavformat/movenc.c`) enforces ISO/IEC 14496-14 specifications. While standard video, audio, and subtitle tracks have defined FourCC box mappings, arbitrary proprietary data tracks with codec `none` (such as Sony's `rtmd` real-time camera metadata, DJI flight logs, or GoPro telemetry) do not have registered MP4 codec tags. Using `-map 0` unconditionally passed these data tracks into the MP4 muxer, which caused immediate header write aborts.

### 2.2 Exact Code Modifications

#### 1. `core/rotation_engine.py` (Stream Mapping Update):
```python
# Before (Failing):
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

# After (Fixed & Compatible):
cmd = [
    ffmpeg_bin,
    "-y",
    "-display_rotation:v:0", str(target_angle),
    "-i", job.staged_path,
    "-map", "0:v",      # Preserves all video streams
    "-map", "0:a?",     # Preserves all audio streams if present
    "-map", "0:s?",     # Preserves all subtitle streams if present
    "-c", "copy",       # Strictly bit-exact stream copy (0 re-encoding)
    "-f", muxer_format,
    temp_dest
]
```

#### 2. `core/metadata_extractor.py` (Data Stream Tracking):
- Added `data_stream_count: int = 0` to `MediaMetadata` dataclass.
- Updated `_extract_via_ffmpeg` and `_parse_probe_data` to count data streams:
  `data_streams = [s for s in parsed_streams if s["type"] == "Data"]`
  `meta.data_stream_count = len(data_streams)`

#### 3. `core/rotation_engine.py` (Warning & Exclusion Record):
- Added `excluded_data_streams: List[str]` and `warning_message: Optional[str]` to `RotationResult`.
- When `meta.data_stream_count > 0`, `RotationEngine` records:
  ```python
  warning_msg = (
      f"Excluded {count} proprietary data stream(s) (e.g. Sony rtmd/telemetry) "
      "incompatible with standard MP4 container muxing. Video and audio preserved bit-exact."
  )
  ```

#### 4. `core/pipeline_worker.py`:
- Records `rot_res.warning_message` in the SQLite database and `job.error_message`, allowing the UI table tooltip to display this processing notice.

---

## 3. Streams Preserved vs. Excluded Matrix

| Stream Index | Type | Codec | In Source | In Rotated Output | Handling |
| :---: | :---: | :---: | :---: | :---: | :--- |
| **`#0:0`** | **Video** | `h264 (High) (avc1)` | Yes (1920x1080) | **Preserved (Bit-Exact)** | Stream copy (`-c copy`), rotation metadata set to 90° CCW |
| **`#0:1`** | **Audio** | `pcm_s16be (twos)` | Yes (Stereo 48kHz) | **Preserved (Bit-Exact)** | Stream copy (`-c copy`), muxed as ISO `ipcm` FourCC |
| **`#0:2`** | **Data** | `none (rtmd)` | Yes (204 kb/s) | **Excluded** | Excluded to prevent container rejection. Incompatible with MP4 standard & Google Photos |

---

## 4. Audio Codec Verification: `pcm_s16be` Compatibility

A critical requirement of Phase 4B.1.1 was investigating whether Sony's `pcm_s16be` audio stream can be safely stream-copied into an MP4 container:

- **Investigation Result:** **100% COMPATIBLE VIA ISO FourCC `ipcm`**.
- FFmpeg's MP4 muxer automatically maps big-endian uncompressed PCM (`pcm_s16be`) to the standard ISO/IEC 23003-3 PCM audio sample entry (`ipcm`).
- Stream hash inspection confirms that zero audio re-encoding occurs:
  - Audio Packet Stream Hash (Source): `ee49e540faa0421573230f39a8dbf7b4139bc3950621537417e0ddc38a5352b1`
  - Audio Packet Stream Hash (Output): `ee49e540faa0421573230f39a8dbf7b4139bc3950621537417e0ddc38a5352b1`
  - **Match:** `True` (Bit-for-bit identical audio payloads).

---

## 5. Live Test on Real Sony Camera Footage (`C0001.MP4`)

A live end-to-end rotation was executed on a staged copy of `/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4`:

```text
[INPUT METADATA]
Container:         mov,mp4,m4a,3gp,3g2,mj2
Resolution:        1920x1080
Video Codec:       h264
Audio Codec:       pcm_s16be (twos)
Data Streams:      1 (rtmd)
Existing Rotation: None (RotationConfidence.MISSING)

[ROTATION OPERATION]
Target Angle:      90° (Rotate Left 90° CCW)
Stream Copy:       -c copy (0 re-encoding)
Status:            SUCCESS (Exit code 0)
Video Hash Match:  True (07f3013a3dba4bd4a1d431e04acc4e6ae088d33498d420c4f076faff05903015)
Audio Hash Match:  True (ee49e540faa0421573230f39a8dbf7b4139bc3950621537417e0ddc38a5352b1)
Warning Message:   Excluded 1 proprietary data stream(s) (e.g. Sony rtmd/telemetry) incompatible with standard MP4 container muxing. Video and audio preserved bit-exact.

[OUTPUT METADATA]
Resolution:        1920x1080
Video Codec:       h264
Audio Codec:       pcm_s16be (ipcm)
Rotation Detected: 90°
Confidence:        RotationConfidence.CONFIRMED_ROTATION
Display Matrix:    90.00 degrees (Rotate Left CCW)
```

### Source File Immutability Verification:
- Source Path: `/Volumes/Untitled/PRIVATE/M4ROOT/CLIP/C0001.MP4`
- SHA-256 Before Test: `a3d4a602d4116010570b9eda04797a70d5347b5a4c428183fc4b3a51c886f898`
- SHA-256 After Test:  `a3d4a602d4116010570b9eda04797a70d5347b5a4c428183fc4b3a51c886f898`
- Status: **UNTOUCHED & BYTE-EXACT IDENTICAL**.

---

## 6. Full Automated Test Suite Results

```text
tests/test_application.py ..........                                     [ 10%]
tests/test_auth_manager.py ..................                            [ 29%]
tests/test_database.py ......                                            [ 36%]
tests/test_file_validation.py .....                                      [ 41%]
tests/test_metadata_extractor.py ...............                         [ 57%]
tests/test_phase2_integration.py ....                                    [ 61%]
tests/test_real_camera_compatibility.py .......                          [ 69%]
tests/test_rotation_engine.py .................                          [ 87%]
tests/test_staging_engine.py ............                                [100%]

============================== 94 passed in 9.13s ==============================
```
- **Total Tests:** 94
- **Passed:** 94 (100%)
- **Failed:** 0
- New dedicated unit test added: `test_sony_xavc_proprietary_data_stream_rotation` in `tests/test_rotation_engine.py`.

---

## 7. Remaining Limitations

1. **Camera Gyro Telemetry for Post-Stabilization Software**:
   Excluding the proprietary `rtmd` track means specialized camera post-stabilization desktop tools (such as Sony Catalyst Browse) that rely on gyro data tracks will not find gyro records in the rotated derivative. The original footage on the SD card remains untouched and available for gyro processing if needed. For media players, video editors, and Google Photos, the rotated derivative plays flawlessly.
2. **Unsupported Container Conversions**:
   RotateFlow continues to strictly forbid container format switching or audio/video transcoding. If a camera container contains a codec fundamentally incompatible with stream copy in that container, RotateFlow will report the error rather than attempting lossy re-encoding.

---

## 8. Completion Gate & Next Steps

- [x] Audit completed before code editing.
- [x] Stream mapping corrected (`0:v`, `0:a?`, `0:s?`).
- [x] `pcm_s16be` audio stream copy verified bit-exact.
- [x] Live Sony sample `C0001.MP4` successfully rotated 90° CCW.
- [x] Original source footage byte-identical and untouched.
- [x] Processing warning record implemented and verified.
- [x] 94/94 automated regression tests passing.

**Status:** STOPPED. Phase 4B.1.1 completed. Ready for user verification.
