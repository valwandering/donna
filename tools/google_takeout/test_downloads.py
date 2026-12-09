"""Downloads-page row parsing, backoff polling, and save-on-click."""

from __future__ import annotations

from pathlib import Path

import pytest

from google_takeout.downloads import (
    DOWNLOADS_URL,
    classify_archive_row,
    extract_archive_name,
    read_archive_rows,
    save_download,
    wait_for_ready_archive,
)
from google_takeout.errors import FetchTimeout
from fakes import FakeDownload, FakePage, Node, show

ARCHIVE = "takeout-20261209T210000Z-001.zip"


def row(text: str, *, control: bool = True) -> Node:
    children = [Node(role="button", name="Download")] if control else []
    return Node(role="row", tag="tr", text=text, children=children)


def test_extract_archive_name_from_real_shapes():
    assert extract_archive_name(f"Dec 9, 2026 {ARCHIVE} 1.2 GB") == ARCHIVE
    assert extract_archive_name("takeout-20261209T210000Z-001.tgz") == "takeout-20261209T210000Z-001.tgz"
    assert extract_archive_name("No archive here") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"{ARCHIVE} In progress", "pending"),
        (f"{ARCHIVE} Being created", "pending"),
        (f"{ARCHIVE} Preparing your archive", "pending"),
        (f"{ARCHIVE} 2 GB Download", "ready"),
        (f"{ARCHIVE} Ready", "ready"),
        ("Nothing to see", "unknown"),
    ],
)
def test_classify_archive_row(text, expected):
    assert classify_archive_row(text) == expected


def test_read_archive_rows_reads_status_and_control():
    page = FakePage(
        [
            row(f"{ARCHIVE} 1.2 GB Ready"),
            row("takeout-20261209T200000Z-002.zip In progress", control=False),
        ]
    )
    rows = read_archive_rows(page)
    assert [item.status for item in rows] == ["ready", "pending"]
    assert rows[0].control is not None
    assert rows[1].control is None


def test_wait_for_ready_archive_polls_with_backoff_and_reports_each_pass():
    page = FakePage()
    visits = {"count": 0}
    statuses: list[str] = []

    def downloads(current: FakePage) -> None:
        visits["count"] += 1
        if visits["count"] < 3:
            show(current, [row(f"{ARCHIVE} In progress", control=False)], url=DOWNLOADS_URL)
        else:
            show(current, [row(f"{ARCHIVE} 1.2 GB Download")], url=DOWNLOADS_URL)

    page.on_goto(DOWNLOADS_URL, downloads)
    ready = wait_for_ready_archive(
        page,
        timeout_s=600,
        poll_s=2,
        poll_max_s=30,
        on_poll=statuses.append,
        clock=lambda: 0.0,
    )
    assert ready.name == ARCHIVE
    assert visits["count"] == 3
    assert statuses and "pending" in statuses[0]


def test_wait_for_ready_archive_times_out_with_the_last_status():
    page = FakePage()
    page.on_goto(
        DOWNLOADS_URL,
        lambda current: show(current, [row(f"{ARCHIVE} In progress", control=False)], url=DOWNLOADS_URL),
    )
    ticks = iter(range(0, 1000, 20))
    with pytest.raises(FetchTimeout, match="In progress|pending"):
        wait_for_ready_archive(page, timeout_s=50, clock=lambda: next(ticks))


def test_save_download_writes_the_suggested_filename(tmp_path: Path):
    page = FakePage()
    page.next_download = FakeDownload(page, ARCHIVE, b"PK\x03\x04payload")
    target = save_download(page, lambda: None, tmp_path)
    assert target.name == ARCHIVE
    assert target.read_bytes().startswith(b"PK\x03\x04")
