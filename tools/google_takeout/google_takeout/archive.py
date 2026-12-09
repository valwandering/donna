"""Archive sniffing and validation for downloaded Takeout files.

A Takeout download is only useful if it is a complete archive: a truncated
``.zip``, an empty file, or an HTML sign-in page saved under a ``.zip`` name all
have to be rejected before anything hands the file to a parser.
"""

from __future__ import annotations

from dataclasses import dataclass
import gzip
from pathlib import Path
import tarfile
import zipfile

from .browser import human_bytes

MIN_ARCHIVE_BYTES = 1024

_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_GZIP_MAGIC = b"\x1f\x8b"
_HTML_PREFIXES = (b"<!doctype html", b"<html", b"<head", b"<?xml")


class ArchiveValidationError(ValueError):
    """The downloaded file is not a usable archive."""


@dataclass(frozen=True)
class ArchiveInfo:
    path: Path
    kind: str
    bytes: int
    members: int | None = None

    def describe(self) -> str:
        parts = [self.kind, human_bytes(self.bytes)]
        if self.members is not None:
            parts.append(f"{self.members} members")
        return ", ".join(parts)


def _sniff(head: bytes) -> str:
    lowered = head.lstrip().lower()
    if any(lowered.startswith(prefix) for prefix in _HTML_PREFIXES):
        return "html"
    if head.startswith(_ZIP_MAGIC):
        return "zip"
    if head.startswith(_GZIP_MAGIC):
        return "gzip"
    if len(head) > 262 and head[257:262] == b"ustar":
        return "tar"
    return "unknown"


def _validate_zip(path: Path, size: int) -> int:
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if not members:
                raise ArchiveValidationError(
                    f"{path.name} is a zip with no members; the export did not finish."
                )
            file_members = [item for item in members if not item.is_dir()] or members
            with archive.open(file_members[0]) as handle:
                handle.read(4096)
            return len(members)
    except ArchiveValidationError:
        raise
    except (zipfile.BadZipFile, EOFError, OSError) as exc:
        raise ArchiveValidationError(
            f"{path.name} is a truncated or corrupt zip ({type(exc).__name__})."
        ) from exc


def _validate_gzip(path: Path) -> int | None:
    try:
        with gzip.open(path, "rb") as handle:
            if not handle.read(4096):
                raise ArchiveValidationError(f"{path.name} is an empty gzip stream.")
    except ArchiveValidationError:
        raise
    except (OSError, EOFError) as exc:
        raise ArchiveValidationError(
            f"{path.name} is a truncated or corrupt gzip archive ({type(exc).__name__})."
        ) from exc
    return None


def _validate_tar(path: Path) -> int:
    try:
        with tarfile.open(path) as archive:
            first = archive.next()
            if first is None:
                raise ArchiveValidationError(f"{path.name} is an empty tar archive.")
            count = 1
            while archive.next() is not None and count < 5000:
                count += 1
            return count
    except ArchiveValidationError:
        raise
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise ArchiveValidationError(
            f"{path.name} is a truncated or corrupt tar archive ({type(exc).__name__})."
        ) from exc


def validate_archive(path: str | Path, *, min_bytes: int = MIN_ARCHIVE_BYTES) -> ArchiveInfo:
    target = Path(path).expanduser()
    if not target.exists():
        raise ArchiveValidationError(f"Archive not found: {target}")
    if not target.is_file():
        raise ArchiveValidationError(f"Not a file: {target}")

    size = target.stat().st_size
    if size < min_bytes:
        raise ArchiveValidationError(
            f"{target.name} is only {size} bytes; that is not a complete archive."
        )

    with target.open("rb") as handle:
        head = handle.read(512)
    kind = _sniff(head)

    if kind == "html":
        raise ArchiveValidationError(
            f"{target.name} is an HTML page, not an archive; the download likely hit a sign-in or error page."
        )
    if kind == "zip":
        return ArchiveInfo(path=target, kind="zip", bytes=size, members=_validate_zip(target, size))
    if kind == "gzip":
        return ArchiveInfo(
            path=target, kind="gzip", bytes=size, members=_validate_gzip(target)
        )
    if kind == "tar":
        return ArchiveInfo(path=target, kind="tar", bytes=size, members=_validate_tar(target))
    raise ArchiveValidationError(
        f"{target.name} is not a zip, tar, or gzip archive (magic bytes {head[:8]!r})."
    )


def describe_archive(path: str | Path) -> str:
    target = Path(path).expanduser()
    try:
        info = validate_archive(target, min_bytes=1)
    except ArchiveValidationError as exc:
        return f"invalid ({exc})"
    except OSError as exc:
        return f"unreadable ({type(exc).__name__})"
    return info.describe()
