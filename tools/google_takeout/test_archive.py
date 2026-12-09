"""Archive validation: good zip, truncated zip, HTML, gzip, empty and unknown files."""

from __future__ import annotations

import gzip
from pathlib import Path
import zipfile

import pytest

from google_takeout.archive import ArchiveValidationError, describe_archive, validate_archive


def make_zip(path: Path, payload: bytes = b"activity log" * 512) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Takeout/My Activity/My Activity.json", payload)
        archive.writestr("Takeout/archive_browser.html", b"<html></html>")
    return path


def test_valid_zip_is_accepted(tmp_path: Path):
    path = make_zip(tmp_path / "takeout.zip")
    info = validate_archive(path, min_bytes=1)
    assert info.kind == "zip"
    assert info.members == 2
    assert info.bytes == path.stat().st_size
    assert "zip" in info.describe()


def test_truncated_zip_is_rejected(tmp_path: Path):
    path = make_zip(tmp_path / "takeout.zip")
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    with pytest.raises(ArchiveValidationError, match="truncated|corrupt"):
        validate_archive(path, min_bytes=1)


def test_html_error_page_is_rejected(tmp_path: Path):
    path = tmp_path / "takeout.zip"
    path.write_text("<!DOCTYPE html><html><body>Sign in to continue</body></html>" + " " * 2048)
    with pytest.raises(ArchiveValidationError, match="HTML page"):
        validate_archive(path)


def test_empty_and_tiny_files_are_rejected(tmp_path: Path):
    empty = tmp_path / "empty.zip"
    empty.write_bytes(b"")
    with pytest.raises(ArchiveValidationError, match="only 0 bytes"):
        validate_archive(empty)

    tiny = tmp_path / "tiny.zip"
    tiny.write_bytes(b"PK\x03\x04")
    with pytest.raises(ArchiveValidationError, match="not a complete archive"):
        validate_archive(tiny)


def test_gzip_archive_is_accepted(tmp_path: Path):
    path = tmp_path / "takeout.tgz"
    with gzip.open(path, "wb") as handle:
        handle.write(b"x" * 4096)
    info = validate_archive(path, min_bytes=1)
    assert info.kind == "gzip"


def test_truncated_gzip_is_rejected(tmp_path: Path):
    path = tmp_path / "takeout.tgz"
    with gzip.open(path, "wb") as handle:
        handle.write(b"x" * 4096)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 3])
    with pytest.raises(ArchiveValidationError, match="truncated|corrupt"):
        validate_archive(path, min_bytes=1)


def test_unknown_magic_is_rejected(tmp_path: Path):
    path = tmp_path / "takeout.zip"
    path.write_bytes(b"not an archive at all" * 100)
    with pytest.raises(ArchiveValidationError, match="not a zip"):
        validate_archive(path)


def test_describe_archive_is_safe_for_broken_files(tmp_path: Path):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"<html>nope</html>" + b" " * 2048)
    assert "invalid" in describe_archive(broken)
