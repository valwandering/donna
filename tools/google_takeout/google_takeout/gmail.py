"""Find the Takeout email in Gmail and pull the archive through the same profile.

The classification and link extraction are pure functions so they can be tested
against real message shapes without a browser. The page layer only searches,
opens the newest result, and reads what is on screen.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from pathlib import Path
import time
from typing import Any, Callable, Sequence

from .browser import capture
from .errors import FetchTimeout, UnexpectedUiError
from .downloads import save_download
from .ui import (
    by_css,
    by_role,
    by_text,
    click,
    fill,
    find,
    pause,
    settle,
    visible_text,
)

GMAIL_URL = "https://mail.google.com/mail/u/0/"
DEFAULT_QUERY = "from:(google) subject:(Your Google data) newer_than:60d"

READY_PATTERNS = (
    "is ready to download",
    "ready to download",
    "download your data",
    "your archive is ready",
    "your google data is ready",
    "your data is ready",
)

PENDING_PATTERNS = (
    "is being created",
    "we'll email you",
    "you'll get an email",
    "preparing your archive",
    "export is in progress",
    "being prepared",
    "when it's ready",
    "will be ready",
)

_TAKEOUT_HOST = "takeout.google.com"
_URL_RE = re.compile(r"https?://[^\s\"'<>()\[\]]+")
_TRAILING_PUNCTUATION = ".,;:!?"

SEARCH_BOX_CANDIDATES = (
    by_role("combobox", name=re.compile("search", re.I)),
    by_css('input[aria-label="Search mail"]'),
    by_css('input[name="q"]'),
    by_role("textbox", name=re.compile("search", re.I)),
)

ROW_CANDIDATES = (
    by_css("tr.zA"),
    by_css("div[role='main'] tr"),
    by_role("row"),
)


@dataclass(frozen=True)
class ArchiveEmail:
    subject: str
    body: str
    links: tuple[str, ...]
    status: str

    @property
    def download_link(self) -> str | None:
        return pick_download_link(self.links)


def extract_links(text: str) -> list[str]:
    """Every http(s) URL in text or HTML, de-duplicated, in order."""

    seen: set[str] = set()
    links: list[str] = []
    for match in _URL_RE.findall(text or ""):
        url = match.rstrip(_TRAILING_PUNCTUATION)
        if url not in seen:
            seen.add(url)
            links.append(url)
    return links


def pick_download_link(links: Sequence[str]) -> str | None:
    """Choose the most likely archive download URL from a message's links."""

    def score(url: str) -> int:
        lowered = url.casefold()
        if _TAKEOUT_HOST in lowered and any(token in lowered for token in ("download", "/dl", "dl=")):
            return 3
        if _TAKEOUT_HOST in lowered:
            return 2
        if "download" in lowered:
            return 1
        return 0

    ranked = sorted(links, key=score, reverse=True)
    if ranked and score(ranked[0]) > 0:
        return ranked[0]
    return None


def find_download_link(text: str) -> str | None:
    return pick_download_link(extract_links(text))


def classify_takeout_email(subject: str, body: str) -> str:
    """``ready`` when the archive link has arrived, ``pending`` while Google builds it."""

    blob = f"{subject or ''}\n{body or ''}".casefold()
    if any(pattern in blob for pattern in READY_PATTERNS):
        return "ready"
    if any(pattern in blob for pattern in PENDING_PATTERNS):
        return "pending"
    return "unknown"


def _state_dump(page: Any, state_dir: str | Path | None, message: str) -> UnexpectedUiError:
    if state_dir is None:
        return UnexpectedUiError(message)
    shot = capture(page, state_dir, 1, "gmail")
    names = [str(path) for path in (shot.screenshot, shot.snapshot) if path]
    suffix = (" Saved " + " and ".join(names) + ".") if names else ""
    return UnexpectedUiError(message + suffix)


def search_inbox(
    page: Any,
    query: str = DEFAULT_QUERY,
    *,
    state_dir: str | Path | None = None,
) -> None:
    page.goto(GMAIL_URL, wait_until="domcontentloaded")
    settle(page)
    if not fill(page, SEARCH_BOX_CANDIDATES, query, timeout_ms=30000):
        raise _state_dump(
            page,
            state_dir,
            "Gmail's search box was not found; the profile may not be signed in to Gmail.",
        )
    try:
        page.keyboard.press("Enter")
    except Exception as exc:
        raise _state_dump(page, state_dir, "Gmail search could not be submitted.") from exc
    settle(page)
    pause(page, 1000)


def _page_links(page: Any) -> list[str]:
    links: list[str] = []
    try:
        anchors = page.locator("a")
        count = min(int(anchors.count()), 200)
    except Exception:
        return links
    for index in range(count):
        try:
            href = anchors.nth(index).get_attribute("href")
        except Exception:
            continue
        if href:
            links.append(href)
    return links


def read_latest_email(
    page: Any,
    *,
    state_dir: str | Path | None = None,
) -> ArchiveEmail | None:
    if find(page, ROW_CANDIDATES, timeout_ms=8000) is None:
        return None
    if not click(page, ROW_CANDIDATES, timeout_ms=8000):
        raise _state_dump(page, state_dir, "The Takeout email row was found but could not be opened.")
    settle(page)

    body = ""
    for candidate in (by_css("div.a3s"), by_css("div[role='main']"), by_css("body")):
        locator = find(page, [candidate], timeout_ms=4000)
        if locator is None:
            continue
        try:
            body = locator.inner_text()
        except Exception:
            body = ""
        if body:
            break
    if not body:
        body = visible_text(page)

    subject = ""
    for candidate in (by_css("h2"), by_role("heading")):
        locator = find(page, [candidate], timeout_ms=1500)
        if locator is not None:
            try:
                subject = locator.inner_text().strip()
            except Exception:
                subject = ""
            if subject:
                break

    links = _page_links(page)
    status = classify_takeout_email(subject, body)
    return ArchiveEmail(subject=subject, body=body, links=tuple(links), status=status)


def wait_for_archive_email(
    page: Any,
    *,
    query: str = DEFAULT_QUERY,
    timeout_s: int = 3600,
    poll_s: int = 60,
    state_dir: str | Path | None = None,
    log: Callable[[str], None] = lambda _message: None,
    clock: Callable[[], float] = time.monotonic,
) -> ArchiveEmail:
    """Poll Gmail for the newest Takeout message until a download link exists."""

    deadline = clock() + timeout_s
    last_seen = "no Takeout email found"
    while True:
        search_inbox(page, query, state_dir=state_dir)
        email = read_latest_email(page, state_dir=state_dir)
        if email is not None:
            if email.status == "ready":
                log(f"Gmail: archive email found ({email.subject or 'no subject'})")
                return email
            last_seen = f"the newest Takeout email is {email.status}"
            log(f"Gmail: {last_seen}; waiting for the ready email")
        if clock() >= deadline:
            raise FetchTimeout(
                f"No downloadable Takeout archive arrived within {timeout_s} seconds ({last_seen})."
            )
        pause(page, max(1, poll_s) * 1000)


def _click_download_link(page: Any, link: str) -> None:
    quoted = link.replace('"', '\\"')
    candidates = (
        by_css(f'a[href="{quoted}"]'),
        by_role("link", name=re.compile("download", re.I)),
        by_role("button", name=re.compile("download", re.I)),
        by_text("Download your data"),
    )
    if not click(page, candidates, timeout_ms=30000):
        raise UnexpectedUiError("The download link in the Takeout email could not be clicked.")


def download_archive(
    page: Any,
    link: str,
    download_dir: str | Path,
    *,
    timeout_s: int = 900,
    log: Callable[[str], None] = lambda _message: None,
    save: Callable[..., Path] | None = None,
) -> Path:
    """Click the download link and return the saved file.

    ``save`` is the download strategy: the profile mode's context sets a
    download path, while an attached context can only be driven through
    Playwright's download object.
    """

    saver = save or save_download
    return saver(
        page,
        lambda: _click_download_link(page, link),
        download_dir,
        timeout_s=timeout_s,
        log=log,
    )
