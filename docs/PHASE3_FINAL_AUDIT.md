# RotateFlow — Phase 3 Final Audit Report (Read-Only)
## Lossless Metadata Rotation Engine & Output Verification Audit

**Date:** 2026-11-24  
**Project:** RotateFlow  
**Project Location:** `/Users/filius/TOOLS VG/RotateFlow`  
**Platform:** macOS Apple Silicon (MacBook Air M4)  
**Audit Scope:** Read-only technical verification of Phase 3 implementation  
**Auditor:** Antigravity Autonomous Agent  
**Final Verdict:** **FAIL (Correction Required before Phase 4 Approval)**

---

## 1. Executive Summary & Audit Verdict

A comprehensive technical and empirical audit of Phase 3 was conducted in strict read-only mode.

### Verdict Summary: **FAIL**

While the foundational engineering in Phase 3 is exceptionally strong (bit-exact stream copy verification, source file immutability, collision-resistant naming, atomic file replacement, and crash recovery are all fully verified and working flawlessly), **a critical sign-inversion defect was discovered in the core rotation calculation**:

> [!CAUTION]
> **CRITICAL DEFECT IDENTIFIED**:
> When processing unrotated footage, `RotationEngine.calculate_target_rotation()` computes `target_angle = 270`.
> In FFmpeg, passing `-display_rotation:v:0 270` instructs media decoders and players to rotate the video **90° CLOCKWISE (Rotate Right)**.
> This was confirmed through pixel-exact comparison with FFmpeg's `transpose=1` (Rotate Right) and native macOS QuickLook rendering.
> As a result, RotateFlow currently rotates videos to the **RIGHT**, directly violating the primary project requirement: **Rotate 90° to the LEFT (Counterclockwise)**.
> Furthermore, the double-rotation prevention logic currently skips files with `existing_rotation == 270` (Rotate Right) while failing to skip files that are already Rotate Left (`existing_rotation == 90`).

---

## 2. Item-by-Item Audit Findings

### 2.1 Audit of `core/rotation_engine.py` & FFmpeg Command Structure

The command executed in `RotationEngine.rotate_video()` is:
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

#### Evaluation:
1. **Option Placement**: `-display_rotation:v:0 <angle>` is correctly positioned as an input option before `-i job.staged_path`. This is required by FFmpeg to set the `AV_PKT_DATA_DISPLAYMATRIX` side data on the demuxer stream.
2. **Stream Copy**: `-c copy` strictly forbids re-encoding.
3. **Muxer Specification**: `-f muxer_format` correctly forces `mp4` or `mov` muxing, allowing the temporary output file to maintain its `.processing.<uuid>.tmp` naming scheme without triggering FFmpeg format deduction errors.
4. **Target Angle Value**: The mathematical value passed as `target_angle` is inverted (explained in Section 2.2 below).

---

### 2.2 Mathematical & Visual Verification of Rotation Direction

The primary objective of RotateFlow is: **Rotate videos 90 degrees counterclockwise (Rotate Left)**.

#### Empirical Test 1: Asymmetric Shape ("L" Shape) Coordinate Tracking
A 400x200 canvas was generated containing an "L" shape with its tall vertical bar on the LEFT edge ($x \in [20, 40], y \in [20, 180]$) and short foot on the bottom.

When rotating a 400x200 canvas **90° Counterclockwise (Rotate Left)**:
- The left edge moves to the **bottom edge**.
- The tall bar must therefore appear along the **bottom horizontal span** ($y \in [260, 379]$).

When rotating **90° Clockwise (Rotate Right)**:
- The left edge moves to the **top edge**.
- The tall bar appears along the **top horizontal span** ($y \in [20, 139]$).

#### Pixel-Exact Comparison with FFmpeg Reference Physical Filters:
Using pixel-level comparison against FFmpeg reference physical rotation filters (`transpose=1` for 90° CW, `transpose=2` for 90° CCW):
```
Comparison 1: -display_rotation 90 vs transpose=2 (Physical CCW / Rotate Left)
Diff: 0 pixels (100.0% Exact Match)

Comparison 2: -display_rotation 90 vs transpose=1 (Physical CW / Rotate Right)
Diff: 10,400 pixels (Mismatch)

Comparison 3: -display_rotation 270 vs transpose=2 (Physical CCW / Rotate Left)
Diff: 10,400 pixels (Mismatch)

Comparison 4: -display_rotation 270 vs transpose=1 (Physical CW / Rotate Right)
Diff: 0 pixels (100.0% Exact Match)
```

#### Empirical Test 2: Upward-Pointing Arrow ($\uparrow$) Direction Test
A 200x200 test video was rendered with a white arrow pointing UP ($\uparrow$):
- **When processed with `-display_rotation:v:0 90`**:
  Arrow bounds: $X \in [60, 179], Y \in [70, 129]$ (Arrowhead at $X=60$ on the left).
  **Result:** Arrow points **LEFT $\leftarrow$ (Rotate Left / 90° CCW)**.
- **When processed with `-display_rotation:v:0 270` (Current Implementation)**:
  Arrow bounds: $X \in [20, 139], Y \in [70, 129]$ (Arrowhead at $X=139$ on the right).
  **Result:** Arrow points **RIGHT $\to$ (Rotate Right / 90° CW)**.

#### Empirical Test 3: Native macOS QuickLook Rendering (`qlmanage`)
Thumbnails generated directly by the macOS operating system (`qlmanage -t`) confirmed:
- `L_rot90.mp4`: Rendered by macOS with the long bar at the **BOTTOM** $\to$ **Rotate Left (90° CCW)**.
- `L_rot270.mp4`: Rendered by macOS with the long bar at the **TOP** $\to$ **Rotate Right (90° CW)**.

#### Root Cause of the Defect:
In FFmpeg source code (`fftools/ffmpeg_opt.c` and `libavutil/display.c`):
```c
// When parsing -display_rotation <angle>:
av_display_rotation_set(matrix, -angle);
```
FFmpeg CLI defines `-display_rotation` in degrees *clockwise*. Internally, FFmpeg applies a **negative sign** (`-angle`) when calling `av_display_rotation_set()`.
When a video player decodes the display matrix, it inverts the matrix to render the picture right-side up.
Consequently:
- Passing `90` produces a visual **90° COUNTERCLOCKWISE** rotation.
- Passing `270` produces a visual **90° CLOCKWISE** rotation.

The current code calculated $\theta_{\text{target}} = (\theta_{\text{curr}} + 270) \pmod{360}$ on the assumption that adding 270 was CCW, which inadvertently resulted in 90° Clockwise rotation.

---

### 2.3 Verification Across Initial Angles (0°, 90°, 180°, 270°)

| Initial State | Current Code Target | Current Visual Result | Required Target Angle | Required Visual Result | Status |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **0° (Unrotated / None)** | `270` | **90° CW (Rotate Right)** | `90` | **90° CCW (Rotate Left)** | **DEFECT** |
| **90° (Already Rotate Left)** | `0` | Reverts to 0° (Unrotated) | `None` (Skip) | Preserve (Already Rotate Left) | **DEFECT** |
| **180° (Inverted)** | `90` | 90° CCW (Total: 270°) | `270` | Total: 270° CCW | **DEFECT** |
| **270° (Rotate Right)** | `None` (Skip) | Leaves as Rotate Right | `0` | Revert to 0° (Rotate Left from 270°) | **DEFECT** |

---

### 2.4 Double-Rotation Prevention & Skip Logic Audit

#### Current Logic (`core/rotation_engine.py`, lines 74-75):
```python
if meta.existing_rotation == 270:
    return None, "already_rotated"
```

#### Evaluation:
- Because the sign convention was inverted, the code considers `existing_rotation == 270` as "already rotated 90° CCW".
- However, as proven in Section 2.2, a file with `existing_rotation == 270` is actually oriented **Rotate Right (90° CW)**.
- Conversely, a video that was already rotated 90° CCW (`existing_rotation == 90`) is NOT skipped; the current code evaluates `norm_angle == 90` and resets it to `0`, effectively un-rotating a correctly oriented file!

#### Required Correction:
- Double-rotation prevention must skip files with `existing_rotation == 90`.
- The formula for any input angle must be:
  $$\theta_{\text{target}} = (\theta_{\text{curr}} + 90) \pmod{360}$$
  with $\theta_{\text{curr}} == 90$ triggering the `already_rotated` skip safeguard.

---

### 2.5 Multi-Stream, Audio, Subtitle & Metadata Track Audit

#### Test Execution:
Tested on synthetic containers with 1 video track, 2 distinct audio tracks (AAC 440Hz & 880Hz), subtitle track, and container metadata tags (`title`, `artist`).

#### Findings:
1. **Stream Copy**: `-map 0 -c copy` cleanly duplicates all streams into the output container.
2. **Metadata Tags**: Container metadata (`title`, `artist`, `creation_time`) are completely preserved.
3. **No Track Dropping**: Secondary audio tracks (e.g. spatial audio, stereo scratch track) remain intact.
4. **Stream Specifiers**: In `RotationEngine.rotate_video()`, packet hashing correctly maps `v_spec = f"0:{meta.video_stream_index}"` and `a_spec = f"0:{meta.audio_stream_index}"`.
5. **Verdict**: **PASS**.

---

### 2.6 Bit-Exact Packet Stream Verification Audit

#### Verification Method:
`RotationEngine.compute_packet_stream_hash()` executes:
```bash
ffmpeg -v error -i <file> -map <stream> -c copy -f hash -hash sha256 -
```

#### Evaluation:
1. **Mathematical Soundness**: This command demuxes the raw elementary bitstream packets directly from the container and feeds packet payloads into SHA-256 without re-encoding.
2. **Re-Encoding Sensitivity**: Verified empirically:
   - Stream copy output: Video packet SHA-256 matches **bit-for-bit** (`True`).
   - Re-encoded output (`-c:v libx264 -crf 0`): SHA-256 diverges completely (`False`).
3. **Real Footage Verification**: On Nikon Z6 III footage (`DSC_2280.MP4`, 58 MB, 1080p 60fps):
   - Video packet hash before: `3b4685ff884d50cb2535035e07a3c306d860ca5f5539ab8888b1f24d77689255`
   - Video packet hash after:  `3b4685ff884d50cb2535035e07a3c306d860ca5f5539ab8888b1f24d77689255`
   - Audio packet hash before: `a5482381b853cf68c2f0f4a43419df1db61e967a5b3a4a98444371fa7969caeb`
   - Audio packet hash after:  `a5482381b853cf68c2f0f4a43419df1db61e967a5b3a4a98444371fa7969caeb`
4. **Verdict**: **PASS**.

---

### 2.7 Source File Immutability Audit

1. **Access Modes**: Source files are opened exclusively in read-only mode (`open(path, "rb")`).
2. **Process Isolation**: In `RotationEngine.rotate_video()`, the input parameter to FFmpeg is `job.staged_path`, never `job.source_path`. The original SD card / source file is completely decoupled from processing.
3. **Integrity Checks**: All tests verify `compute_file_sha256(source_path)` before and after execution; hashes match 100%.
4. **Verdict**: **PASS**.

---

### 2.8 Atomic File Operations, Error Handling & Crash Recovery Audit

1. **Atomic Finalization**: Outputs are initially written to `.processing.<uuid>.tmp` and finalized via `os.replace(temp_dest, final_dest)`. Because both paths reside in `<workspace>/RotateFlow_Workspace/processed/`, the rename is atomic at the filesystem inode level.
2. **Failure Rollback**: In `core/rotation_engine.py`, any failure (non-zero exit code, timeout, verification failure) triggers `cls._safe_remove(temp_dest)`. No partial or corrupted files remain.
3. **Collision Resistance**: If a file of the same name exists, `RotationEngine` appends `_1.mp4`, `_2.mp4`. Existing outputs are never overwritten.
4. **Crash Cleanup**: `cleanup_orphaned_processing_files()` correctly purges stale temporary files matching `^(.+)\.processing\.([0-9a-f]{32})\.tmp$` upon startup, while safely retaining active processing jobs and non-matching files.
5. **Verdict**: **PASS**.

---

## 3. Summary of Compliance Against Mandatory Rules

| Mandatory Rule | Audit Finding | Status |
| :--- | :--- | :---: |
| **Never modify original source files** | Source opened read-only; SHA-256 verified identical before & after | **PASS** |
| **Never re-encode video or audio** | `-c copy` strictly enforced; verified by packet stream SHA-256 | **PASS** |
| **Lossless 90° CCW rotation (Rotate Left)** | Command applies `270`, which results in **90° Clockwise** rotation | **FAIL** |
| **Double-rotation prevention** | Skips `270` instead of `90`; skips wrong orientation | **FAIL** |
| **Never overwrite processed outputs** | Collision-resistant indexer (`_1.mp4`, `_2.mp4`) verified | **PASS** |
| **Atomic temporary file operations** | Temporary file `.processing.<uuid>.tmp` finalized with `os.replace` | **PASS** |
| **Crash recovery of temporary files** | Startup cleanup verified with active job protection | **PASS** |
| **No claim of untested cameras** | Sony a6400 compatibility explicitly remains unverified | **PASS** |
| **No Google Photos upload in Phase 3** | Zero network or OAuth activity executed | **PASS** |

---

## 4. Required Remediation Plan (Phase 3.1)

To bring Phase 3 into full compliance, the following corrective actions must be executed in a limited corrective phase (Phase 3.1) upon user approval:

1. **Correct Target Angle Calculation in `core/rotation_engine.py`**:
   Update `calculate_target_rotation(meta)`:
   - For unrotated files (`existing_rotation is None` or `0`): Target angle must be **`90`** (Rotate Left 90° CCW).
   - For files with `existing_rotation == 90`: Return `(None, "already_rotated")` (Double-rotation prevention for files already Rotate Left).
   - For files with `existing_rotation == 180`: Target angle must be **`270`** (180° + 90° CCW = 270° CCW).
   - For files with `existing_rotation == 270` (Rotate Right): Target angle must be **`0`** (270° CW + 90° CCW = 0° Upright).

2. **Update Output Angle Verification in `core/rotation_engine.py`**:
   Adjust `is_angle_matched` to verify that unrotated input results in `out_meta.existing_rotation == 90`.

3. **Update Test Expectations in `tests/test_rotation_engine.py`**:
   Update assertions in unit and integration tests to reflect the verified CCW orientation (`target == 90` for unrotated clips, skip on `90`).
   Add visual assertion tests (arrow / asymmetric shape) directly into the test suite.

---

## 5. Auditor Recommendation

**Verdict: FAIL** due to the sign-inversion defect.

**Recommendation:** Halt transition to Phase 4. Proceed immediately with **Phase 3.1: Rotation Sign & Double-Rotation Correction** to apply the remediation steps outlined above, followed by re-verification.
