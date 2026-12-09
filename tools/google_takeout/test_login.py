"""Sign-in outcome classification and both login paths, against fake pages."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from google_takeout.credentials import Credentials
from google_takeout.login import (
    ACCOUNT_URL,
    LoginOutcome,
    classify_signin,
    ensure_signed_in,
    verify_session,
)
from fakes import FakePage, Node, show

PWD_URL = "https://accounts.google.com/v3/signin/challenge/pwd"
OTP_URL = "https://accounts.google.com/v3/signin/challenge/totp"
IDENTIFIER_URL = "https://accounts.google.com/v3/signin/identifier"


def account_nodes(email: str = "val@example.com") -> list[Node]:
    return [
        Node(role="heading", name="Personal info", text=f"{email} Manage your Google account"),
        Node(role="link", name="Sign out", text="Sign out"),
    ]


def identifier_nodes(
    password_action: Callable[[FakePage], None] | None = None,
    otp_action: Callable[[FakePage], None] | None = None,
) -> list[Node]:
    def next_step(current: FakePage) -> None:
        show(current, password_nodes(password_action, otp_action), url=PWD_URL)

    return [
        Node(
            role="textbox",
            tag="input",
            name="Email or phone",
            attrs={"type": "email", "label": "Email or phone"},
        ),
        Node(role="button", name="Next", action=next_step),
    ]


def password_nodes(
    action: Callable[[FakePage], None] | None = None,
    otp_action: Callable[[FakePage], None] | None = None,
) -> list[Node]:
    def next_step(current: FakePage) -> None:
        show(current, otp_nodes(otp_action), url=OTP_URL)

    return [
        Node(
            role="textbox",
            tag="input",
            name="Enter your password",
            attrs={"type": "password", "label": "Enter your password"},
        ),
        Node(role="button", name="Next", action=action or next_step),
    ]


def otp_nodes(action: Callable[[FakePage], None] | None = None) -> list[Node]:
    def finish(current: FakePage) -> None:
        current.signed_in_email = "val@example.com"
        show(current, account_nodes(), url=ACCOUNT_URL)

    return [
        Node(
            role="textbox",
            tag="input",
            name="Enter code",
            attrs={"autocomplete": "one-time-code", "label": "Enter the code"},
        ),
        Node(role="button", name="Next", action=action or finish),
    ]


def build_page(
    *,
    password_action: Callable[[FakePage], None] | None = None,
    otp_action: Callable[[FakePage], None] | None = None,
    signed_in_email: str | None = None,
) -> FakePage:
    page = FakePage(url="about:blank")
    page.signed_in_email = signed_in_email

    def myaccount(current: FakePage) -> None:
        if current.signed_in_email:
            show(current, account_nodes(current.signed_in_email), url=ACCOUNT_URL)
        else:
            show(current, identifier_nodes(password_action, otp_action), url=IDENTIFIER_URL)

    def signin(current: FakePage) -> None:
        show(current, identifier_nodes(password_action, otp_action), url=IDENTIFIER_URL)

    page.on_goto("myaccount.google.com", myaccount)
    page.on_goto("accounts.google.com", signin)
    return page


@pytest.mark.parametrize(
    ("url", "text", "captcha", "expected"),
    [
        ("https://myaccount.google.com/", "Manage your Google account", False, LoginOutcome.OK),
        ("https://accounts.google.com/v3/signin/pwd", "Wrong password. Try again.", False, LoginOutcome.BAD_PASSWORD),
        ("https://accounts.google.com/v3/signin/pwd", "Couldn't find your Google Account", False, LoginOutcome.BAD_PASSWORD),
        ("https://accounts.google.com/v3/signin/totp", "Wrong code. Try again.", False, LoginOutcome.BAD_OTP),
        ("https://accounts.google.com/v3/signin/totp", "That code didn't work", False, LoginOutcome.BAD_OTP),
        ("https://accounts.google.com/v3/signin/challenge", "Check your phone and tap Yes", False, LoginOutcome.NEEDS_HUMAN),
        ("https://accounts.google.com/v3/signin/challenge", "Verify it's you", False, LoginOutcome.NEEDS_HUMAN),
        ("https://accounts.google.com/v3/signin/challenge", "Enter the code", False, None),
        (
            "https://accounts.google.com/sorry/index",
            "Our systems have detected unusual traffic from your computer network.",
            False,
            LoginOutcome.BLOCKED_IP,
        ),
        ("https://accounts.google.com/v3/signin/identifier", "", True, LoginOutcome.NEEDS_HUMAN),
    ],
)
def test_classify_signin_covers_every_outcome(url, text, captcha, expected):
    assert classify_signin(url, text, has_captcha_frame=captcha) is expected


def test_verify_session_reports_a_signed_in_profile(tmp_path: Path):
    page = build_page(signed_in_email="val@example.com")
    result = verify_session(page, state_dir=tmp_path, account="val@example.com")
    assert result.ok
    assert result.reused_session
    assert "skipped" in result.detail


def test_verify_session_flags_a_different_account(tmp_path: Path):
    page = build_page(signed_in_email="someone@example.com")
    result = verify_session(page, state_dir=tmp_path, account="val@example.com")
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert "someone@example.com" in result.detail
    assert not result.arm_block


def test_verify_session_signed_out_asks_for_the_one_manual_step(tmp_path: Path):
    page = build_page()
    result = verify_session(page, state_dir=tmp_path, manual_hint="google-chrome --user-data-dir=x")
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert "not signed in" in result.detail
    assert "google-chrome --user-data-dir=x" in result.detail
    assert not result.arm_block, "a simply unseeded profile must not arm the 24h block"
    assert result.artifacts and all(Path(item).exists() for item in result.artifacts)


def test_verify_session_classifies_an_ip_block_and_arms_the_block(tmp_path: Path):
    page = FakePage()
    page.on_goto(
        "myaccount.google.com",
        lambda current: show(
            current,
            [],
            url="https://accounts.google.com/sorry/index",
            text="Our systems have detected unusual traffic from your computer network.",
        ),
    )
    result = verify_session(page, state_dir=tmp_path)
    assert result.outcome is LoginOutcome.BLOCKED_IP
    assert result.arm_block
    assert result.artifacts


def test_ensure_signed_in_walks_email_password_and_totp_once():
    page = build_page()
    credentials = Credentials(
        email="val@example.com", password="correct horse", otp=lambda: "123456"
    )
    result = ensure_signed_in(page, credentials)
    assert result.ok
    assert page.fills == [
        ("Email or phone", "val@example.com"),
        ("Enter your password", "correct horse"),
        ("Enter code", "123456"),
    ]
    assert page.clicks.count("Next") == 3


def test_bad_password_stops_without_retrying():
    def wrong_password(current: FakePage) -> None:
        show(current, [], url=PWD_URL, text="Wrong password. Try again.")

    page = build_page(password_action=wrong_password)
    credentials = Credentials(email="val@example.com", password="wrong", otp=lambda: "123456")
    result = ensure_signed_in(page, credentials)
    assert result.outcome is LoginOutcome.BAD_PASSWORD
    assert not result.arm_block
    assert page.fills.count(("Enter your password", "wrong")) == 1
    assert page.clicks.count("Next") == 2


def test_device_verification_is_one_sentence_and_arms_the_block():
    def check_phone(current: FakePage) -> None:
        show(
            current,
            [],
            url="https://accounts.google.com/v3/signin/challenge/ipp",
            text="Check your phone. Tap Yes on your phone to continue.",
        )

    page = build_page(password_action=check_phone)
    credentials = Credentials(email="val@example.com", password="pw", otp=lambda: "123456")
    result = ensure_signed_in(page, credentials)
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert result.arm_block


def test_missing_totp_source_is_configuration_not_a_block():
    page = build_page()
    credentials = Credentials(email="val@example.com", password="pw", otp=None)
    result = ensure_signed_in(page, credentials)
    assert result.outcome is LoginOutcome.NEEDS_HUMAN
    assert "no TOTP secret" in result.detail
    assert not result.arm_block


def test_bad_otp_is_classified_and_not_retried():
    def rejected_code(current: FakePage) -> None:
        show(current, [], url=OTP_URL, text="Wrong code. Try again.")

    page = build_page(otp_action=rejected_code)
    credentials = Credentials(email="val@example.com", password="pw", otp=lambda: "000000")
    result = ensure_signed_in(page, credentials)
    assert result.outcome is LoginOutcome.BAD_OTP
    assert page.fills.count(("Enter code", "000000")) == 1
