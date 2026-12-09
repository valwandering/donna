"""Attach to the machine's managed Chrome over CDP instead of launching one.

A Capy cloud machine already runs a permanent Chrome with a persistent profile
at ``~/.capy/browser/profile`` and a DevTools endpoint on ``127.0.0.1:61100``.
Google binds a signed-in session to the machine's hardware key, so the session
lives in that profile and cannot be copied elsewhere; the pipeline therefore
attaches to that browser rather than owning one.

The rules this module exists to enforce:

* the browser is shared, long-lived, and holds a human's session, so it is
  never closed and its context is never closed;
* only tabs this pipeline opened are closed;
* downloads cannot be routed by a path on an attached context, so each click is
  captured with ``page.expect_download()`` and written with ``save_as()``;
* a human signs in on the visible desktop, so attach mode only ever reports
  what it sees and never types a credential.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Callable, Iterator
import urllib.error
import urllib.request

from .archive import ArchiveValidationError, validate_archive
from .browser import DEFAULT_OUT_DIR, capture, sanitize_url
from .downloads import safe_filename
from .errors import BrowserError, FetchTimeout, PipelineError, UnexpectedUiError
from .login import (
    ACCOUNT_URL,
    LoginOutcome,
    classify_signin,
    detect_account_email,
    has_captcha,
    is_account_page,
)
from .ui import settle, visible_text

DEFAULT_CDP_URL = "http://127.0.0.1:61100"
CDP_ENV_VAR = "DONNA_CDP_URL"

CONSENT_PATTERNS = (
    "before you continue to google",
    "to continue, google will share",
    "review your choices",
    "google will share some of your data",
    "i agree to the use of",
    "manage your google account choices",
)


def resolve_cdp_url(explicit: str | None = None, *, environ: dict[str, str] | None = None) -> str:
    """``--cdp-url`` first, then ``DONNA_CDP_URL``, then the managed Chrome's port."""

    source = os.environ if environ is None else environ
    for candidate in (explicit, source.get(CDP_ENV_VAR)):
        if candidate is not None and str(candidate).strip():
            return str(candidate).strip().rstrip("/")
    return DEFAULT_CDP_URL


def probe_endpoint(url: str = DEFAULT_CDP_URL, *, timeout_s: float = 2.0) -> tuple[bool, str]:
    """Ask the DevTools endpoint who it is, without attaching to it."""

    target = f"{(url or DEFAULT_CDP_URL).rstrip('/')}/json/version"
    try:
        with urllib.request.urlopen(target, timeout=timeout_s) as response:  # noqa: S310 - loopback
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        return False, str(reason)
    if not isinstance(payload, dict):
        return False, "the endpoint did not answer with DevTools version JSON"
    browser = str(payload.get("Browser") or "unknown browser")
    return True, browser


@dataclass
class AttachedSession:
    """A set of tabs in the managed Chrome. The browser outlives this object."""

    browser: Any
    context: Any
    cdp_url: str
    out_dir: Path
    download_dir: Path
    pages: list[Any] = field(default_factory=list)
    mode: str = "attach"

    @property
    def state_dir(self) -> Path:
        return self.out_dir / ".state"

    @property
    def page(self) -> Any:
        if self.pages:
            return self.pages[-1]
        return self.new_tab("start")

    def new_tab(self, label: str = "stage") -> Any:
        """Open a tab for one stage and remember it, so cleanup stays scoped."""

        page = self.context.new_page()
        self.pages.append(page)
        return page

    def close(self) -> None:
        """Close only our own tabs; never the shared context or the browser."""

        for page in reversed(self.pages):
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                continue
        self.pages.clear()


@contextmanager
def _playwright_connector(url: str) -> Iterator[Any]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise BrowserError(
            "Playwright is not installed; run tools/google_takeout/bootstrap.sh."
        ) from exc

    with sync_playwright() as playwright:
        yield playwright.chromium.connect_over_cdp(url)


@contextmanager
def open_attached_session(
    cdp_url: str = DEFAULT_CDP_URL,
    out_dir: str | Path = DEFAULT_OUT_DIR,
    *,
    default_timeout_ms: int = 30000,
    connector: Callable[[str], Any] | None = None,
) -> Iterator[AttachedSession]:
    """Attach to the managed Chrome and reuse its default browser context."""

    url = resolve_cdp_url(cdp_url)
    out = Path(out_dir).expanduser()
    download_dir = out / "downloads"
    try:
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        download_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise BrowserError(f"Could not create the output directory: {exc}") from exc

    with ExitStack() as stack:
        try:
            browser = stack.enter_context((connector or _playwright_connector)(url))
        except BrowserError:
            raise
        except PipelineError:
            raise
        except Exception as exc:
            first = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
            raise BrowserError(
                f"Could not attach to the managed Chrome at {url}: {first}. "
                "Attach mode never launches a browser; start the managed Chrome, "
                "or pass --mode profile to launch a separate profile."
            ) from exc

        contexts = list(getattr(browser, "contexts", None) or [])
        context = contexts[0] if contexts else None
        if context is None:
            raise BrowserError(
                f"The managed Chrome at {url} exposed no browser context to attach to."
            )
        try:
            context.set_default_timeout(default_timeout_ms)
        except Exception:
            pass

        session = AttachedSession(
            browser=browser,
            context=context,
            cdp_url=url,
            out_dir=out,
            download_dir=download_dir,
        )
        try:
            yield session
        finally:
            session.close()


@dataclass(frozen=True)
class AttachVerification:
    """What the managed Chrome shows on ``myaccount.google.com``."""

    outcome: LoginOutcome
    kind: str
    detail: str
    email: str | None = None
    artifacts: tuple[str, ...] = ()
    reused_session: bool = True
    arm_block: bool = False

    @property
    def ok(self) -> bool:
        return self.outcome is LoginOutcome.OK


def _consent_visible(url: str, text: str) -> bool:
    if "consent" in (url or "").casefold():
        return True
    blob = (text or "").casefold()
    return any(pattern in blob for pattern in CONSENT_PATTERNS)


def _signed_out(url: str) -> bool:
    return "accounts.google.com" in (url or "").casefold()


def _artifacts(page: Any, state_dir: str | Path | None, kind: str) -> tuple[str, ...]:
    if state_dir is None:
        return ()
    shot = capture(page, state_dir, 1, f"attach-{kind}")
    return tuple(str(path) for path in (shot.screenshot, shot.snapshot) if path)


def verify_attached_session(
    page: Any,
    *,
    state_dir: str | Path | None = None,
    account: str | None = None,
    log: Callable[[str], None] = lambda _message: None,
) -> AttachVerification:
    """Load the account page in the managed Chrome and classify what appears.

    Nothing is typed: the human signs in on the visible desktop. The result is
    ``ok`` or ``needs_human`` with a ``kind`` of ``signed_out``, ``challenge``,
    ``consent``, ``blocked_ip``, ``wrong_account``, or ``unknown``.
    """

    page.goto(ACCOUNT_URL, wait_until="domcontentloaded")
    settle(page)
    url = getattr(page, "url", "") or ""

    if is_account_page(url):
        email = detect_account_email(page)
        if account and email and email.casefold() != account.casefold():
            detail = (
                f"The managed Chrome is signed in as {email}, not {account}; "
                "sign the browser in as the right account by hand, or drop --account."
            )
            log(detail)
            return AttachVerification(
                outcome=LoginOutcome.NEEDS_HUMAN,
                kind="wrong_account",
                detail=detail,
                email=email,
                artifacts=_artifacts(page, state_dir, "wrong-account"),
            )
        detail = (
            f"Signed in as {email} in the managed Chrome." if email else "Signed in in the managed Chrome."
        )
        log(f"Google session: ok ({detail})")
        return AttachVerification(
            outcome=LoginOutcome.OK, kind="ok", detail=detail, email=email
        )

    text = visible_text(page)
    if _consent_visible(url, text):
        detail = (
            "The managed Chrome is signed in but Google is showing a consent screen; "
            "review and accept it by hand on the visible desktop, then rerun --stage verify."
        )
        log(detail)
        return AttachVerification(
            outcome=LoginOutcome.NEEDS_HUMAN,
            kind="consent",
            detail=detail,
            artifacts=_artifacts(page, state_dir, "consent"),
        )

    outcome = classify_signin(url, text, has_captcha_frame=has_captcha(page))
    if outcome is LoginOutcome.BLOCKED_IP:
        detail = (
            "Google is blocking this machine's IP (unusual-traffic page); "
            "the export cannot proceed from here."
        )
        log(detail)
        return AttachVerification(
            outcome=LoginOutcome.BLOCKED_IP,
            kind="blocked_ip",
            detail=detail,
            artifacts=_artifacts(page, state_dir, "blocked-ip"),
        )
    if outcome is LoginOutcome.NEEDS_HUMAN:
        detail = (
            "Google asked for a human step (verification, passkey, or captcha) in the managed "
            "Chrome; complete it on the visible desktop, then rerun --stage verify."
        )
        log(detail)
        return AttachVerification(
            outcome=LoginOutcome.NEEDS_HUMAN,
            kind="challenge",
            detail=detail,
            artifacts=_artifacts(page, state_dir, "challenge"),
        )
    if _signed_out(url):
        detail = (
            "The managed Chrome is not signed in to Google. Sign in once by hand on the "
            "visible desktop (the browser stays open), then rerun --stage verify."
        )
        log(detail)
        return AttachVerification(
            outcome=LoginOutcome.NEEDS_HUMAN,
            kind="signed_out",
            detail=detail,
            artifacts=_artifacts(page, state_dir, "signed-out"),
        )

    detail = (
        "The managed Chrome did not reach a recognizable Google account page "
        f"({sanitize_url(url) or 'no url'}); sign in by hand on the visible desktop and retry."
    )
    log(detail)
    return AttachVerification(
        outcome=LoginOutcome.NEEDS_HUMAN,
        kind="unknown",
        detail=detail,
        artifacts=_artifacts(page, state_dir, "unknown"),
    )


def save_attached_download(
    page: Any,
    click_target: Callable[[], None],
    download_dir: str | Path,
    *,
    timeout_s: int = 900,
    log: Callable[[str], None] = lambda _message: None,
) -> Path:
    """Capture one click's download and write it into ``download_dir``.

    An attached context has no configurable download path, so the file is taken
    from Playwright and validated here: an HTML sign-in page saved under a
    ``.zip`` name has to fail with a readable message, not reach the parser.
    """

    directory = Path(download_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    try:
        with page.expect_download(timeout=timeout_s * 1000) as pending:
            click_target()
    except UnexpectedUiError:
        raise
    except Exception as exc:
        raise FetchTimeout(
            f"The download did not start within {timeout_s} seconds ({type(exc).__name__})."
        ) from exc

    download = pending.value
    if download is None:
        raise FetchTimeout(f"The download did not start within {timeout_s} seconds.")

    name = safe_filename(getattr(download, "suggested_filename", "") or "takeout.zip")
    target = directory / name
    try:
        download.save_as(str(target))
    except Exception as exc:
        raise FetchTimeout(
            f"The download could not be saved to {target} ({type(exc).__name__})."
        ) from exc

    if not target.exists() or target.stat().st_size == 0:
        raise UnexpectedUiError(
            f"The download saved no bytes to {target}; Google may have answered with an error page."
        )
    try:
        info = validate_archive(target)
    except ArchiveValidationError as exc:
        raise UnexpectedUiError(f"Downloaded file is not a usable archive: {exc}") from exc

    log(f"download: saved {target.name} ({info.describe()})")
    return target
