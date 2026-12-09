"""Poll Takeout's own downloads page for the finished archive.

This is the primary retrieval path: after an export is requested, Google lists
it at ``https://takeout.google.com/settings/takeout/downloads`` with a status
and, once ready, a download control. Links on that page live for about seven
days and tolerate a handful of downloads, so this path is more reliable than
parsing the notification email.

The row classifiers and archive-name extraction are pure functions so they can
be tested against the strings Google actually renders.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from pathlib import Path
import time
from typing import Any, Callable

from .browser import capture
from .errors import FetchTimeout, UnexpectedUiError
from .ui import by_role, click, find, locator_text, pause, settle

DOWNLOADS_URL = "https://takeout.google.com/settings/takeout/downloads"

READY_MARKERS = ("ready", "download")
PENDING_MARKERS = (
    "in progress",
    "being created",
    "creating",
    "preparing",
    "not ready",
    "pending",
    "queued",
    "processing",
    "will be ready",
)

_ARCHIVE_NAME_RE = re.compile(r"takeout[-_.A-Za-z0-9]*\.(?:zip|tgz|tar\.gz)", re.IGNORECASE)


@dataclass(frozen=True)
class ArchiveRow:
    name: str
    status: str
    text: str
    control: Any | None = None


def extract_archive_name(text: str) -> str | None:
    match = _ARCHIVE_NAME_RE.search(text or "")
    return match.group(0) if match else None


def classify_archive_row(text: str) -> str:
    """``ready``, ``pending``, or ``unknown`` for one downloads-page row."""

    blob = (text or "").casefold()
    if not extract_archive_name(blob):
        return "unknown"
    if any(marker in blob for marker in PENDING_MARKERS):
        return "pending"
    if any(marker in blob for marker in READY_MARKERS):
        return "ready"
    return "unknown"


def _row_locator(page: Any) -> Any | None:
    for candidate in (
        lambda current: current.get_by_role("row"),
        lambda current: current.locator("table tr"),
        lambda current: current.locator("tr"),
    ):
        try:
            locator = candidate(page)
            if locator.count() > 0:
                return locator
        except Exception:
            continue
    return None


def _control_in(row: Any) -> Any | None:
    for candidate in (
        lambda current: current.get_by_role("button", name=re.compile("download", re.I)),
        lambda current: current.get_by_role("link", name=re.compile("download", re.I)),
        lambda current: current.locator("a"),
        lambda current: current.locator("button"),
    ):
        try:
            locator = candidate(row)
            if locator.count() > 0:
                return locator.first
        except Exception:
            continue
    return None


def read_archive_rows(page: Any) -> list[ArchiveRow]:
    rows = _row_locator(page)
    if rows is None:
        return []
    result: list[ArchiveRow] = []
    try:
        count = min(int(rows.count()), 50)
    except Exception:
        return result
    for index in range(count):
        try:
            row = rows.nth(index)
            text = locator_text(row)
        except Exception:
            continue
        name = extract_archive_name(text)
        if not name:
            continue
        result.append(
            ArchiveRow(
                name=name,
                status=classify_archive_row(text),
                text=text,
                control=_control_in(row),
            )
        )
    return result


def open_downloads_page(page: Any, *, state_dir: str | Path | None = None) -> None:
    page.goto(DOWNLOADS_URL, wait_until="domcontentloaded")
    settle(page)
    if "accounts.google.com" in (getattr(page, "url", "") or ""):
        raise UnexpectedUiError(
            "The Takeout downloads page redirected to sign-in; the profile session is no longer valid."
        )
    if find(
        page,
        [
            by_role("heading", name=re.compile("download", re.I)),
            by_role("row"),
            by_role("link", name=re.compile("download", re.I)),
            by_role("button", name=re.compile("create export", re.I)),
        ],
        timeout_ms=45000,
    ) is None:
        message = "The Takeout downloads page never rendered a recognizable archive list."
        if state_dir is not None:
            shot = capture(page, state_dir, 1, "downloads")
            names = [str(path) for path in (shot.screenshot, shot.snapshot) if path]
            if names:
                message += " Saved " + " and ".join(names) + "."
        raise UnexpectedUiError(message)


def _is_signed_out(page: Any) -> bool:
    return "accounts.google.com" in (getattr(page, "url", "") or "")


def wait_for_ready_archive(
    page: Any,
    *,
    timeout_s: int = 21600,
    poll_s: int = 120,
    poll_max_s: int = 300,
    state_dir: str | Path | None = None,
    log: Callable[[str], None] = lambda _message: None,
    on_poll: Callable[[str], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ArchiveRow:
    """Reload the downloads page with backoff until a ready archive row appears."""

    deadline = clock() + timeout_s
    interval = max(1, poll_s)
    last = "no archive rows yet"
    while True:
        open_downloads_page(page, state_dir=state_dir)
        rows = read_archive_rows(page)
        ready = next((row for row in rows if row.status == "ready"), None)
        if ready is not None:
            log(f"Takeout: downloads page lists a ready archive ({ready.name})")
            return ready
        if rows:
            last = "; ".join(f"{row.name}: {row.status}" for row in rows[:3])
        if on_poll is not None:
            on_poll(last)
        log(f"Takeout: still preparing ({last}); next check in {interval}s")
        if clock() >= deadline:
            raise FetchTimeout(
                f"No ready archive appeared on the Takeout downloads page within {timeout_s} seconds ({last})."
            )
        pause(page, interval * 1000)
        interval = min(int(interval * 1.5) + 10, max(interval, poll_max_s))


def safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).name).strip("._") or "takeout.zip"
    return cleaned


def wait_for_new_download(
    directory: Path,
    before: set[str],
    timeout_s: int,
    page: Any,
) -> Path | None:
    deadline = time.monotonic() + timeout_s
    while True:
        candidates = [
            path
            for path in directory.glob("*")
            if path.is_file()
            and path.name not in before
            and not path.name.endswith(".crdownload")
            and path.stat().st_size > 0
        ]
        if candidates:
            candidates.sort(key=lambda path: path.stat().st_mtime)
            newest = candidates[-1]
            size = newest.stat().st_size
            pause(page, 1500)
            if newest.exists() and newest.stat().st_size == size:
                return newest
        if time.monotonic() >= deadline:
            return None
        pause(page, 2000)


def save_download(
    page: Any,
    click_target: Callable[[], None],
    download_dir: str | Path,
    *,
    timeout_s: int = 900,
    log: Callable[[str], None] = lambda _message: None,
) -> Path:
    """Click a download control and return the file that lands on disk."""

    directory = Path(download_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    before = {path.name for path in directory.glob("*")}

    download = None
    try:
        with page.expect_download(timeout=timeout_s * 1000) as pending:
            click_target()
        download = pending.value
    except UnexpectedUiError:
        raise
    except Exception:
        download = None

    if download is not None:
        name = safe_filename(getattr(download, "suggested_filename", "") or "takeout.zip")
        target = directory / name
        download.save_as(str(target))
        if target.exists() and target.stat().st_size > 0:
            log(f"download: saved {target.name}")
            return target

    target = wait_for_new_download(directory, before, timeout_s, page)
    if target is None:
        raise FetchTimeout(f"The download did not land in {directory} within {timeout_s} seconds.")
    log(f"download: saved {target.name}")
    return target


def click_row_download(page: Any, row: ArchiveRow) -> None:
    if row.control is not None:
        try:
            row.control.click(timeout=30000)
            return
        except Exception:
            pass
    if not click(
        page,
        [
            by_role("button", name=re.compile("download", re.I)),
            by_role("link", name=re.compile("download", re.I)),
        ],
        timeout_ms=30000,
    ):
        raise UnexpectedUiError(f"The download control for {row.name} could not be clicked.")
