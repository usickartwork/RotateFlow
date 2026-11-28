"""Unit tests for video file validation and source integrity."""
import hashlib
import os
import tempfile
import pytest
from core.file_validator import FileValidator, ValidationResult


def _hash_file(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


def test_valid_mp4_and_mov():
    with tempfile.TemporaryDirectory() as td:
        p_mp4 = os.path.join(td, "test_clip.mp4")
        with open(p_mp4, "wb") as f:
            f.write(b"SAMPLE_MP4_CONTENT_123456789")

        p_mov = os.path.join(td, "HERO_SHOT.MOV")
        with open(p_mov, "wb") as f:
            f.write(b"SAMPLE_MOV_CONTENT_987654321")

        # Validate MP4
        res_mp4 = FileValidator.validate_file(p_mp4)
        assert res_mp4.is_valid
        assert res_mp4.filename == "test_clip.mp4"
        assert res_mp4.file_extension == ".mp4"
        assert res_mp4.file_size == 28

        # Validate MOV (case-insensitive)
        res_mov = FileValidator.validate_file(p_mov)
        assert res_mov.is_valid
        assert res_mov.filename == "HERO_SHOT.MOV"
        assert res_mov.file_extension == ".mov"


def test_unsupported_extensions():
    with tempfile.TemporaryDirectory() as td:
        p_avi = os.path.join(td, "unsupported.avi")
        with open(p_avi, "wb") as f:
            f.write(b"AVI_BYTES")

        p_txt = os.path.join(td, "readme.txt")
        with open(p_txt, "wb") as f:
            f.write(b"TXT_BYTES")

        res_avi = FileValidator.validate_file(p_avi)
        assert not res_avi.is_valid
        assert "Unsupported format" in res_avi.error_message

        res_txt = FileValidator.validate_file(p_txt)
        assert not res_txt.is_valid
        assert "Unsupported format" in res_txt.error_message


def test_missing_and_empty_files():
    with tempfile.TemporaryDirectory() as td:
        p_missing = os.path.join(td, "non_existent.mp4")
        res_missing = FileValidator.validate_file(p_missing)
        assert not res_missing.is_valid
        assert "does not exist" in res_missing.error_message

        p_empty = os.path.join(td, "empty.mp4")
        open(p_empty, "wb").close()
        res_empty = FileValidator.validate_file(p_empty)
        assert not res_empty.is_valid
        assert "0 bytes" in res_empty.error_message


def test_batch_validation_and_duplicate_prevention():
    with tempfile.TemporaryDirectory() as td:
        p1 = os.path.join(td, "v1.mp4")
        p2 = os.path.join(td, "v2.mov")
        p3 = os.path.join(td, "bad.txt")

        for p in [p1, p2, p3]:
            with open(p, "wb") as f:
                f.write(b"TEST_BYTES")

        existing = {os.path.normpath(p1)}

        # Pass p1 (existing duplicate), p2 (valid), p3 (invalid), and p2 again (batch duplicate)
        valid, invalid, dups = FileValidator.validate_batch([p1, p2, p3, p2], existing_paths=existing)

        assert len(valid) == 1
        assert valid[0].path == os.path.normpath(p2)

        assert len(invalid) == 1
        assert invalid[0].path == os.path.normpath(p3)

        assert len(dups) == 2
        assert os.path.normpath(p1) in dups


def test_source_files_never_modified():
    """Verify that validation never modifies, moves, or changes the source file."""
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "precious_original.mp4")
        sample_bytes = b"EXACT_ORIGINAL_CAMERA_STREAM_BYTES_DO_NOT_ALTER"
        with open(src, "wb") as f:
            f.write(sample_bytes)

        hash_before = _hash_file(src)
        stat_before = os.stat(src)

        # Run validation multiple times
        res = FileValidator.validate_file(src)
        assert res.is_valid
        _ = FileValidator.validate_batch([src, src])

        hash_after = _hash_file(src)
        stat_after = os.stat(src)

        assert hash_before == hash_after
        assert stat_before.st_size == stat_after.st_size
        assert stat_before.st_mtime == stat_after.st_mtime
