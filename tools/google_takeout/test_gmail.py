"""Gmail fallback: link extraction, ready/pending classification, mailbox walk."""

from __future__ import annotations

import pytest

from google_takeout.errors import FetchTimeout
from google_takeout.gmail import (
    GMAIL_URL,
    classify_takeout_email,
    extract_links,
    find_download_link,
    pick_download_link,
    wait_for_archive_email,
)
from fakes import FakePage, Node, show

DOWNLOAD_URL = "https://takeout.google.com/download/abc123"


def inbox_nodes(open_row) -> list[Node]:
    return [
        Node(
            role="combobox",
            tag="input",
            name="Search mail",
            attrs={"aria-label": "Search mail", "name": "q"},
        ),
        Node(role="row", tag="tr", name="Your Google data is ready to download", action=open_row),
    ]


def email_nodes(text: str, subject: str = "Your Google data is ready to download") -> list[Node]:
    return [
        Node(role="heading", tag="h2", name=subject),
        Node(role="generic", tag="div", cls="a3s", text=text),
        Node(role="link", tag="a", name="Download your data", href=DOWNLOAD_URL),
    ]


def test_extract_links_from_text_and_html():
    text = (
        "Visit https://takeout.google.com/download/abc123 to get your archive. "
        "Help: https://support.google.com/accounts. "
        "Again: https://takeout.google.com/download/abc123"
    )
    assert extract_links(text) == [
        "https://takeout.google.com/download/abc123",
        "https://support.google.com/accounts",
    ]
    html = '<a href="https://takeout.google.com/download/xyz">Download your data</a>'
    assert extract_links(html) == ["https://takeout.google.com/download/xyz"]


def test_pick_download_link_prefers_takeout_download_urls():
    links = [
        "https://support.google.com/accounts/answer/3024190",
        "https://myaccount.google.com/",
        DOWNLOAD_URL,
    ]
    assert pick_download_link(links) == DOWNLOAD_URL
    assert pick_download_link(["https://support.google.com/"]) is None
    assert find_download_link(f"Your data: {DOWNLOAD_URL}") == DOWNLOAD_URL


@pytest.mark.parametrize(
    ("subject", "body", "expected"),
    [
        ("Your Google data is ready to download", "Click Download your data", "ready"),
        ("Your Google data is ready", "Your archive is ready to download.", "ready"),
        ("Your Google data export is being created", "We'll email you when it's ready.", "pending"),
        ("Your Google data", "We are preparing your archive. You'll get an email.", "pending"),
        ("Your Google data", "Nothing recognizable", "unknown"),
    ],
)
def test_classify_takeout_email(subject, body, expected):
    assert classify_takeout_email(subject, body) == expected


def test_wait_for_archive_email_returns_the_ready_message():
    page = FakePage()

    def open_email(current: FakePage) -> None:
        show(current, email_nodes("Your archive is ready. Download your data."), url="https://mail.google.com/mail/u/0/#inbox/1")

    page.on_goto(GMAIL_URL, lambda current: show(current, inbox_nodes(open_email), url=GMAIL_URL))
    email = wait_for_archive_email(page, timeout_s=60, poll_s=1, clock=lambda: 0.0)

    assert email.status == "ready"
    assert email.download_link == DOWNLOAD_URL
    assert "ready" in email.subject.casefold()


def test_wait_for_archive_email_reports_pending_until_the_deadline():
    page = FakePage()

    def open_email(current: FakePage) -> None:
        show(
            current,
            email_nodes(
                "Your export is being created. We'll email you when it is ready.",
                subject="Your Google data export is being created",
            ),
            url="https://mail.google.com/mail/u/0/#inbox/1",
        )

    page.on_goto(GMAIL_URL, lambda current: show(current, inbox_nodes(open_email), url=GMAIL_URL))
    ticks = iter([0, 0, 40, 80, 120, 160])
    with pytest.raises(FetchTimeout, match="pending"):
        wait_for_archive_email(page, timeout_s=100, poll_s=1, clock=lambda: next(ticks))
