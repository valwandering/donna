"""Attach mode: CDP endpoint resolution, tab scoping, verification, downloads.

Every test drives fakes: no browser is launched, no endpoint is contacted, and
no Google page is loaded. The strict browser/context doubles fail the test if
anything tries to close the shared managed Chrome.
"""

from __future__ import annotations

from contextlib import contextmanager
import io
from pathlib import Path
from typing import Any, Iterator
import zipfile

import pytest

from google_takeout import attach, gmail
from google_takeout import run as runner
from google_takeout.attach import (
    DEFAULT_CDP_URL,
    open_attached_session,
    resolve_cdp_url,
    save_attached_download,
    verify_attached_session,
)
from google_takeout.credentials import Redactor
from google_takeout.downloads import DOWNLOADS_URL
from google_takeout.errors import EXIT_OK, FetchTimeout, UnexpectedUiError
from google_takeout.login import ACCOUNT_URL, LoginOutcome
from google_takeout.state import PipelineState
from fakes import FakeDownload, FakePage, Node, show

SIGNIN_URL = "https://accounts.google.com/v3/signin/identifier"
CHALLENGE_URL = "https://accounts.google.com/v3/signin/challenge/ipp"
CONSENT_URL = "https://accounts.google.com/v3/signin/consent"


class FakeTab(FakePage):
    """A tab that records its own closure, so cleanup stays observable."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class StrictContext:
    def __init__(self, pages: list[Any] | None = None) -> None:
        self.pages = list(pages or [])
        self.opened: list[FakeTab] = []
        self.timeout: int | None = None

    def set_default_timeout(self, milliseconds: int) -> None:
        self.timeout = milliseconds

    def new_page(self) -> FakeTab:
        tab = FakeTab(url="about:blank")
        self.opened.append(tab)
        self.pages.append(tab)
        return tab

    def close(self) -> None:  # pragma: no cover - asserted never to run
        raise AssertionError("attach mode must never close the shared browser context")


class StrictBrowser:
    def __init__(self, context: StrictContext) -> None:
        self.contexts = [context]

    def close(self) -> None:  # pragma: no cover - asserted never to run
        raise AssertionError("attach mode must never close the managed Chrome")


def strict_connector(browser: StrictBrowser, seen: list[str] | None = None):
    @contextmanager
    def connector(url: str) -> Iterator[StrictBrowser]:
        if seen is not None:
            seen.append(url)
        yield browser

    return connector


def account_page(email: str = "val@example.com") -> FakeTab:
    page = FakeTab(url="about:blank")
    page.on_goto(
        "myaccount.google.com",
        lambda current: show(
            current,
            [
                Node(role="heading", name="Personal info", text=f"{email} Manage your Google account"),
                Node(role="link", name="Sign out", text="Sign out"),
            ],
            url=ACCOUNT_URL,
        ),
    )
    return page


def signed_out_page() -> FakeTab:
    page = FakeTab(url="about:blank")
    page.on_goto(
        "myaccount.google.com",
        lambda current: show(
            current,
            [Node(role="textbox", name="Email or phone", attrs={"type": "email"})],
            url=SIGNIN_URL,
        ),
    )
    return page


def challenge_page() -> FakeTab:
    page = FakeTab(url="about:blank")
    page.on_goto(
        "myaccount.google.com",
        lambda current: show(
            current,
            [],
            url=CHALLENGE_URL,
            text="Verify it's you. Check your phone and tap Yes to continue.",
        ),
    )
    return page


def make_zip(payload: bytes = b"{}" * 800) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Takeout/My Activity/My Activity.json", payload)
    return buffer.getvalue()


def test_cdp_url_defaults_to_the_managed_chrome_and_honors_the_env():
    assert resolve_cdp_url(None, environ={}) == DEFAULT_CDP_URL
    assert DEFAULT_CDP_URL == "http://127.0.0.1:61100"
    assert resolve_cdp_url(None, environ={"DONNA_CDP_URL": "http://127.0.0.1:9222/"}) == (
        "http://127.0.0.1:9222"
    )
    assert resolve_cdp_url(" http://127.0.0.1:9333 ", environ={}) == "http://127.0.0.1:9333"


def test_attach_session_opens_its_own_tabs_and_closes_only_those(tmp_path: Path):
    context = StrictContext(pages=[FakeTab(url="https://example.com/")])
    browser = StrictBrowser(context)
    seen: list[str] = []

    with open_attached_session(
        "http://127.0.0.1:61100", tmp_path, connector=strict_connector(browser, seen)
    ) as session:
        first = session.new_tab("verify")
        second = session.new_tab("fetch")
        assert session.mode == "attach"
        assert session.state_dir == tmp_path / ".state"
        assert (tmp_path / "downloads").is_dir()
        assert context.timeout == 30000
        assert seen == ["http://127.0.0.1:61100"]
        assert first is not second

    assert first.closed and second.closed
    assert context.pages[0].closed is False, "a tab we did not open must stay open"
    assert browser.contexts == [context], "the browser itself is never closed"


def test_attach_session_reports_an_unreachable_endpoint_without_launching(tmp_path: Path):
    def refusing(url: str):
        @contextmanager
        def connector() -> Iterator[Any]:
            raise ConnectionRefusedError("connect ECONNREFUSED 127.0.0.1:61100")
            yield  # pragma: no cover

        return connector()

    with pytest.raises(Exception) as error:
        with open_attached_session("http://127.0.0.1:61100", tmp_path, connector=refusing):
            pytest.fail("an unreachable endpoint must not yield a session")

    message = str(error.value)
    assert "Could not attach to the managed Chrome" in message
    assert "--mode profile" in message
    assert not (tmp_path / "downloads" / "takeout.zip").exists()


def test_attach_session_requires_a_browser_context(tmp_path: Path):
    browser = StrictBrowser(StrictContext())
    browser.contexts = []

    with pytest.raises(Exception, match="no browser context"):
        with open_attached_session(
            DEFAULT_CDP_URL, tmp_path, connector=strict_connector(browser)
        ):
            pytest.fail("a browser with no context must not yield a session")


def test_verify_reports_the_signed_in_email(tmp_path: Path):
    result = verify_attached_session(account_page("val@example.com"), state_dir=tmp_path)
    assert result.ok
    assert result.outcome is LoginOutcome.OK
    assert result.kind == "ok"
    assert result.email == "val@example.com"
    assert "val@example.com" in result.detail
    assert result.arm_block is False


def test_verify_classifies_signed_out_without_typing_or_arming_a_block(tmp_path: Path):
    page = signed_out_page()
    result = verify_attached_session(page, state_dir=tmp_path, account="val@example.com")
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert result.kind == "signed_out"
    assert "sign in" in result.detail.casefold()
    assert "visible desktop" in result.detail
    assert result.arm_block is False, "attach mode never arms the 24h block"
    assert page.fills == [], "attach mode never types a credential"
    assert result.artifacts and all(Path(item).exists() for item in result.artifacts)


def test_verify_classifies_a_challenge_and_a_consent_screen(tmp_path: Path):
    challenge = verify_attached_session(challenge_page(), state_dir=tmp_path)
    assert challenge.outcome is LoginOutcome.NEEDS_HUMAN
    assert challenge.kind == "challenge"
    assert challenge.arm_block is False

    consent = FakeTab(url="about:blank")
    consent.on_goto(
        "myaccount.google.com",
        lambda current: show(
            current,
            [],
            url=CONSENT_URL,
            text="Before you continue to Google, review your choices.",
        ),
    )
    result = verify_attached_session(consent, state_dir=tmp_path)
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert result.kind == "consent"


def test_verify_flags_a_different_account(tmp_path: Path):
    result = verify_attached_session(
        account_page("someone@example.com"), state_dir=tmp_path, account="val@example.com"
    )
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert result.kind == "wrong_account"
    assert result.email == "someone@example.com"


def test_verify_classifies_an_unrecognized_page(tmp_path: Path):
    page = FakeTab(url="about:blank")
    page.on_goto("myaccount.google.com", lambda current: show(current, [], url="https://example.com/"))
    result = verify_attached_session(page, state_dir=tmp_path)
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert result.kind == "unknown"


def make_context(tmp_path: Path, argv: list[str]) -> tuple[runner.Context, list[str]]:
    parser = runner.build_parser()
    args = parser.parse_args(argv)
    paths = runner.resolve_paths(args)
    messages: list[str] = []
    state = PipelineState(
        profile_dir=str(paths.profile), out_dir=str(paths.out), account=args.account
    )
    context = runner.Context(
        args=args,
        paths=paths,
        state=state,
        say=messages.append,
        redactor=Redactor([]),
        mode=runner.resolve_mode(args),
        cdp_url=resolve_cdp_url(args.cdp_url),
        saver=save_attached_download,
    )
    return context, messages


class FakeAttachSession:
    def __init__(self, tabs: list[FakeTab]) -> None:
        self.queue = list(tabs)
        self.labels: list[str] = []
        self.page = FakeTab(url="about:blank")

    def new_tab(self, label: str = "stage") -> FakeTab:
        self.labels.append(label)
        return self.queue.pop(0)


def test_stage_dispatch_opens_one_tab_per_stage_and_marks_attach_mode(tmp_path: Path):
    out = tmp_path / "out"
    context, messages = make_context(
        tmp_path, ["--stage", "verify", "--out-dir", str(out), "--account", "val@example.com"]
    )
    assert context.mode == "attach"

    session = FakeAttachSession([account_page("val@example.com")])
    code = runner.execute_stages(session, context)

    assert code == EXIT_OK
    assert session.labels == ["verify"]
    state = PipelineState.load(context.paths.state, profile_dir="x", out_dir=str(out))
    assert state.status_of("login") == "ok"
    assert state.stages["login"]["mode"] == "attach"
    assert state.stages["login"]["email"] == "val@example.com"
    assert any("Signed in as val@example.com" in line for line in messages)


def test_stage_dispatch_stops_on_a_signed_out_managed_chrome(tmp_path: Path):
    out = tmp_path / "out"
    context, messages = make_context(tmp_path, ["--stage", "verify", "--out-dir", str(out)])
    session = FakeAttachSession([signed_out_page()])

    code = runner.execute_stages(session, context)

    assert code != EXIT_OK
    state = PipelineState.load(context.paths.state, profile_dir="x", out_dir=str(out))
    assert state.status_of("login") == "needs_human"
    assert not (out / ".state" / runner.AUTH_BLOCK_FILENAME).exists()
    assert any("not signed in" in line for line in messages)


def test_attach_download_saves_and_validates_the_archive(tmp_path: Path):
    payload = make_zip()
    page = FakePage()
    page.next_download = FakeDownload(page, "takeout-20261209T210000Z-001.zip", payload)
    logs: list[str] = []

    target = save_attached_download(page, lambda: None, tmp_path / "downloads", log=logs.append)

    assert target.parent == tmp_path / "downloads"
    assert target.read_bytes() == payload
    assert logs and "saved takeout-20261209T210000Z-001.zip" in logs[0]


def test_attach_download_rejects_an_html_page_saved_as_a_zip(tmp_path: Path):
    page = FakePage()
    page.next_download = FakeDownload(
        page,
        "takeout.zip",
        b"<!doctype html><html><body>Sign in to continue</body></html>" * 40,
    )

    with pytest.raises(UnexpectedUiError) as error:
        save_attached_download(page, lambda: None, tmp_path / "downloads")

    message = str(error.value)
    assert "HTML page" in message
    assert "takeout.zip" in message


def test_attach_download_rejects_a_truncated_or_empty_file(tmp_path: Path):
    page = FakePage()
    page.next_download = FakeDownload(page, "takeout.zip", b"PK\x03\x04")
    with pytest.raises(UnexpectedUiError, match="not a complete archive"):
        save_attached_download(page, lambda: None, tmp_path / "downloads")

    empty = FakePage()
    empty.next_download = FakeDownload(empty, "takeout.zip", b"")
    with pytest.raises(UnexpectedUiError, match="saved no bytes"):
        save_attached_download(empty, lambda: None, tmp_path / "downloads")


def test_attach_download_times_out_when_the_click_opens_nothing(tmp_path: Path):
    page = FakePage()
    with pytest.raises(FetchTimeout):
        save_attached_download(page, lambda: None, tmp_path / "downloads", timeout_s=1)


def test_attach_module_has_no_browser_or_context_close_call():
    source = Path(attach.__file__).read_text(encoding="utf-8")
    assert "browser.close" not in source
    assert "context.close" not in source


def test_status_reports_attach_mode_without_attaching(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setattr(runner, "probe_endpoint", lambda url, **_kwargs: (False, "Connection refused"))

    code = runner.main(["--stage", "status", "--no-live", "--out-dir", str(tmp_path / "out")])

    assert code == EXIT_OK
    text = capsys.readouterr().out
    assert "mode:      attach" in text
    assert "cdp:       http://127.0.0.1:61100" in text
    assert "reachable: no" in text
    assert "session:   not checked" in text
    assert "profile:" in text, "attach mode still names the profile it does not use"
    assert not (tmp_path / "out").exists(), "status must not create anything"


def test_status_surfaces_an_unreachable_endpoint_on_a_live_check(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setattr(runner, "probe_endpoint", lambda url, **_kwargs: (False, "Connection refused"))

    code = runner.main(["--stage", "status", "--out-dir", str(tmp_path / "out")])

    assert code == EXIT_OK
    text = capsys.readouterr().out
    assert "session:   could not be checked" in text
    assert "127.0.0.1:61100" in text


def test_dry_run_names_attach_mode_and_launches_nothing(tmp_path: Path, capsys):
    out = tmp_path / "out"
    code = runner.main(
        ["--dry-run", "--stage", "all", "--out-dir", str(out), "--profile-dir", str(tmp_path / "profile")]
    )
    assert code == EXIT_OK
    text = capsys.readouterr().out
    assert "mode:         attach" in text
    assert "cdp url:      http://127.0.0.1:61100" in text
    assert "unused in attach mode" in text
    assert "none (sign in on the visible desktop)" in text
    assert not out.exists() and not (tmp_path / "profile").exists()


def test_downloads_fetch_hands_the_click_to_the_attach_saver(tmp_path: Path):
    out = tmp_path / "out"
    context, _messages = make_context(tmp_path, ["--stage", "fetch", "--out-dir", str(out)])
    page = FakeTab(url=DOWNLOADS_URL)
    page.on_goto(
        DOWNLOADS_URL,
        lambda current: show(
            current,
            [
                Node(
                    role="row",
                    tag="tr",
                    text="takeout-20261209T210000Z-001.zip 1.2 GB Download",
                    children=[Node(role="button", name="Download")],
                )
            ],
            url=DOWNLOADS_URL,
        ),
    )
    calls: list[tuple[Path, int]] = []

    def saver(page_, click_target, directory, *, timeout_s, log):
        calls.append((Path(directory), timeout_s))
        return Path(directory) / "takeout-20261209T210000Z-001.zip"

    context.saver = saver
    target = runner._fetch_from_downloads(context, page)

    assert calls == [(context.paths.downloads, context.args.download_timeout)]
    assert target.name == "takeout-20261209T210000Z-001.zip"


def test_gmail_download_passes_the_save_strategy(tmp_path: Path):
    page = FakePage()
    seen: list[Path] = []

    def saver(page_, click_target, directory, *, timeout_s, log):
        seen.append(Path(directory))
        return Path(directory) / "takeout.zip"

    target = gmail.download_archive(page, "https://takeout.google.com/download", tmp_path, save=saver)

    assert seen == [tmp_path]
    assert target.name == "takeout.zip"
