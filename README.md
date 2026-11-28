# RotateFlow

**Local Video Rotator & Google Photos Uploader for macOS**

RotateFlow is a native-feeling macOS desktop application built for high-throughput, privacy-first video orientation correction and Google Photos staging.

## Core Philosophy
- **Strictly Local:** Video processing occurs locally on your Apple Silicon hardware. Video files are never uploaded to third-party transcoding services.
- **Original Source Integrity:** Source videos from Finder or SD cards are strictly read-only and never modified, renamed, moved, or deleted.
- **Lossless Priority:** The primary rotation strategy is container metadata transformation (instant, 0 re-encoding, preserving exact streams).
- **External Workspace:** Staging and processing are managed on designated external storage volumes to protect internal drive capacity.

## Tech Stack
- macOS Apple Silicon (ARM64)
- Python 3.9+
- PySide6 6.9.3 (Qt for Python)
- SQLite 3 (WAL mode)
- FFmpeg 7.1 with Apple Silicon VideoToolbox

## Project Structure
```text
RotateFlow/
├── main.py                     # Entry point
├── requirements.txt            # Pinned dependencies
├── app/                        # Application bootstrap & lifecycle
├── core/                       # File validation & settings engine
├── storage/                    # SQLite database & data models
├── ui/                         # PySide6 desktop interface components
├── tests/                      # Automated test suite
└── docs/                       # Phase reports and technical documentation
```

## Running the Application

### macOS:
```bash
# Activate virtual environment
source .venv/bin/activate

# Launch RotateFlow
python3 main.py
```

### Windows:
```cmd
# Setup virtual environment and dependencies (or double-click setup_windows.bat)
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Launch RotateFlow (or double-click run.bat)
python main.py
```

## Running Tests
```bash
# macOS
.venv/bin/pytest tests/ -v

# Windows
.venv\Scripts\pytest tests/ -v
```
