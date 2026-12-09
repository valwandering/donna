"""Small, page-agnostic helpers shared by the login, export and mail stages.

Everything here takes a Playwright page (or a test double with the same small
surface) and a list of candidate locators, so an unfamiliar page fails into a
readable dump instead of a stack trace from a single brittle selector.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Pattern, Sequence
import time

# Injectable so tests can resolve long waits instantly.
clock = time.monotonic

Candidate = Callable[[Any], Any]
Matcher = str | Pattern[str]


def by_role(role: str, name: Matcher | None = None) -> Candidate:
    return lambda page: page.get_by_role(role, name=name)


def by_label(name: Matcher) -> Candidate:
    return lambda page: page.get_by_label(name)


def by_text(text: Matcher, exact: bool = False) -> Candidate:
    return lambda page: page.get_by_text(text, exact=exact)


def by_css(selector: str) -> Candidate:
    return lambda page: page.locator(selector)


def nth(candidate: Candidate, index: int) -> Candidate:
    return lambda page: candidate(page).nth(index)

def last(candidate: Candidate) -> Candidate:
    return lambda page: candidate(page).last


def _count(locator: Any) -> int:
    try:
        return int(locator.count())
    except Exception:
        return 0


def _first_visible(page: Any, candidates: Iterable[Candidate]) -> Any | None:
    for candidate in candidates:
        try:
            locator = candidate(page)
        except Exception:
            continue
        if _count(locator) == 0:
            continue
        try:
            target = locator.first
            if target.is_visible():
                return target
        except Exception:
            continue
    return None


def find(
    page: Any,
    candidates: Sequence[Candidate],
    *,
    timeout_ms: int = 8000,
    poll_ms: int = 200,
) -> Any | None:
    """Return the first visible locator from ``candidates``, waiting briefly."""

    deadline = clock() + timeout_ms / 1000
    while True:
        target = _first_visible(page, candidates)
        if target is not None:
            return target
        if clock() >= deadline:
            return None
        pause(page, poll_ms)


def pause(page: Any, milliseconds: int) -> None:
    try:
        page.wait_for_timeout(milliseconds)
    except Exception:
        time.sleep(milliseconds / 1000)


def click(
    page: Any,
    candidates: Sequence[Candidate],
    *,
    timeout_ms: int = 8000,
) -> bool:
    target = find(page, candidates, timeout_ms=timeout_ms)
    if target is None:
        return False
    try:
        target.click(timeout=timeout_ms)
        return True
    except Exception:
        return False


def fill(
    page: Any,
    candidates: Sequence[Candidate],
    value: str,
    *,
    timeout_ms: int = 8000,
) -> bool:
    target = find(page, candidates, timeout_ms=timeout_ms)
    if target is None:
        return False
    try:
        target.fill(value)
        return True
    except Exception:
        return False


def is_checked(locator: Any) -> bool:
    try:
        return bool(locator.is_checked())
    except Exception:
        try:
            return locator.get_attribute("aria-checked") == "true"
        except Exception:
            return False


def check(
    page: Any,
    candidates: Sequence[Candidate],
    *,
    timeout_ms: int = 8000,
) -> bool:
    target = find(page, candidates, timeout_ms=timeout_ms)
    if target is None:
        return False
    if is_checked(target):
        return True
    try:
        target.check(timeout=timeout_ms)
    except Exception:
        try:
            target.click(timeout=timeout_ms)
        except Exception:
            return False
    return is_checked(target)


def locator_text(locator: Any) -> str:
    for reader in (
        lambda: locator.inner_text(),
        lambda: locator.text_content(),
        lambda: locator.get_attribute("aria-label"),
    ):
        try:
            value = reader()
        except Exception:
            continue
        if value:
            return str(value).strip()
    return ""


def visible_text(page: Any) -> str:
    for reader in (
        lambda: page.locator("body").first.inner_text(),
        lambda: page.inner_text("body"),
        lambda: page.content(),
    ):
        try:
            value = reader()
        except Exception:
            continue
        if value:
            return str(value)
    return ""


def has_text(page: Any, patterns: Sequence[str]) -> str | None:
    blob = visible_text(page).casefold()
    for pattern in patterns:
        if pattern.casefold() in blob:
            return pattern
    return None


def wait_for_text(
    page: Any,
    patterns: Sequence[str],
    *,
    timeout_ms: int = 60000,
    poll_ms: int = 500,
) -> str | None:
    deadline = clock() + timeout_ms / 1000
    while True:
        match = has_text(page, patterns)
        if match is not None:
            return match
        if clock() >= deadline:
            return None
        pause(page, poll_ms)


def settle(page: Any, *, timeout_ms: int = 15000, pause_ms: int = 250) -> None:
    """Wait for the page to stop changing, tolerating pages that never idle."""

    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:
        pass
    pause(page, pause_ms)
