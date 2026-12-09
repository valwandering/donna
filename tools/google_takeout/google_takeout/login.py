"""Sign-in for the Google Takeout pipeline: seeded profile first, form login optional.

Two entry points:

``verify_session``
    The primary mode. It opens the persistent profile, loads
    ``myaccount.google.com``, and reports ``ok`` or ``needs_human``. No
    credential is typed and nothing is retried.

``ensure_signed_in``
    The optional fallback. It fills email, password and (when challenged) a
    TOTP code exactly once, then verifies the same way. Every outcome is
    classified; a human-only challenge stops the run with one sentence and a
    screenshot instead of looping.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import re
from typing import Any, Callable

from .browser import capture, manual_login_command
from .credentials import Credentials
from .ui import by_css, by_label, by_role, by_text, click, fill, find, settle, visible_text

ACCOUNT_URL = "https://myaccount.google.com/"
SIGNIN_URL = "https://accounts.google.com/"

_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

BLOCKED_IP_PATTERNS = (
    "unusual traffic",
    "automated queries",
    "our systems have detected",
    "temporarily blocked",
    "this network has been blocked",
    "access is temporarily blocked",
    "your computer or network may be sending",
)

BAD_OTP_PATTERNS = (
    "wrong code",
    "invalid code",
    "incorrect code",
    "that code didn't work",
    "code you entered is incorrect",
    "check the code and try again",
    "invalid verification code",
    "the code is invalid",
)

BAD_PASSWORD_PATTERNS = (
    "wrong password",
    "incorrect password",
    "couldn't find your google account",
    "enter a valid email",
    "password is incorrect",
    "account doesn't exist",
    "account not found",
    "couldn’t find your google account",
)

HUMAN_PATTERNS = (
    "verify it's you",
    "verify it’s you",
    "confirm your identity",
    "check your phone",
    "tap yes",
    "try another way",
    "choose another way to sign in",
    "captcha",
    "recaptcha",
    "this browser or app may not be secure",
    "device verification",
    "sign in with a passkey",
    "use your passkey",
    "we want to make sure it's you",
    "select a phone",
    "we noticed unusual activity",
)

DEVICE_PROMPTS = (
    "check your phone",
    "tap yes",
    "verify it's you",
    "verify it’s you",
    "confirm your identity",
    "try another way",
    "choose another way to sign in",
    "select a phone",
    "sign in with a passkey",
    "use your passkey",
    "we noticed unusual activity",
)

class LoginOutcome(str, Enum):
    OK = "ok"
    BAD_PASSWORD = "bad_password"
    BAD_OTP = "bad_otp"
    NEEDS_HUMAN = "needs_human"
    BLOCKED_IP = "blocked_ip"


@dataclass(frozen=True)
class LoginResult:
    outcome: LoginOutcome
    detail: str
    reused_session: bool = False
    artifacts: tuple[str, ...] = ()
    arm_block: bool = False

    @property
    def ok(self) -> bool:
        return self.outcome is LoginOutcome.OK


def is_account_page(url: str) -> bool:
    if not url:
        return False
    base = url.split("#", 1)[0].split("?", 1)[0]
    return base.startswith("https://myaccount.google.com")


def detect_account_email(page: Any) -> str | None:
    try:
        text = visible_text(page)
    except Exception:
        return None
    match = _EMAIL_PATTERN.search(text)
    return match.group(0) if match else None


def has_captcha(page: Any) -> bool:
    for candidate in (
        by_css('iframe[title*="recaptcha" i]'),
        by_css('iframe[src*="recaptcha"]'),
        by_css("#captcha"),
    ):
        try:
            if candidate(page).count() > 0:
                return True
        except Exception:
            continue
    return False


def classify_signin(url: str, text: str, *, has_captcha_frame: bool = False) -> LoginOutcome | None:
    """Map a sign-in page to exactly one outcome, or ``None`` when it is neutral."""

    blob = (text or "").casefold()
    if any(pattern in blob for pattern in BLOCKED_IP_PATTERNS):
        return LoginOutcome.BLOCKED_IP
    if has_captcha_frame:
        return LoginOutcome.NEEDS_HUMAN
    if any(pattern in blob for pattern in BAD_OTP_PATTERNS):
        return LoginOutcome.BAD_OTP
    if any(pattern in blob for pattern in BAD_PASSWORD_PATTERNS):
        return LoginOutcome.BAD_PASSWORD
    if any(pattern in blob for pattern in HUMAN_PATTERNS):
        return LoginOutcome.NEEDS_HUMAN
    if is_account_page(url):
        return LoginOutcome.OK
    return None


def detect_challenge(page: Any) -> str | None:
    """Return ``otp``, ``device``, or ``None`` for the current sign-in step."""

    blob = visible_text(page).casefold()
    if any(prompt in blob for prompt in DEVICE_PROMPTS):
        return "device"
    for candidate in (
        by_css('input[autocomplete="one-time-code"]'),
        by_css('input[name="totpPin"]'),
        by_css('input[type="tel"]'),
        by_label(re.compile("code", re.IGNORECASE)),
    ):
        try:
            locator = candidate(page)
            if locator.count() > 0 and locator.first.is_visible():
                return "otp"
        except Exception:
            continue
    if "enter the code" in blob or "verification code" in blob or "authenticator" in blob:
        return "otp"
    return None


def _email_field():
    return (
        by_label(re.compile("email or phone", re.IGNORECASE)),
        by_css('input[type="email"]'),
        by_css('input[name="identifier"]'),
        by_role("textbox", name=re.compile("email", re.IGNORECASE)),
    )


def _password_field():
    return (
        by_label(re.compile("password", re.IGNORECASE)),
        by_css('input[type="password"]'),
        by_css('input[name="password"]'),
    )


def _otp_field():
    return (
        by_css('input[autocomplete="one-time-code"]'),
        by_css('input[name="totpPin"]'),
        by_css('input[type="tel"]'),
        by_label(re.compile("code", re.IGNORECASE)),
    )


def _next_button():
    return (
        by_role("button", name=re.compile(r"^next$", re.IGNORECASE)),
        by_css("#identifierNext"),
        by_css("#passwordNext"),
        by_text("Next", exact=True),
    )


def _failure(
    page: Any,
    outcome: LoginOutcome,
    detail: str,
    *,
    state_dir: str | Path | None,
    step: int,
    reused_session: bool = False,
    arm_block: bool = False,
) -> LoginResult:
    artifacts: list[str] = []
    if state_dir is not None:
        shot = capture(page, state_dir, step, outcome.value)
        artifacts = [str(path) for path in (shot.screenshot, shot.snapshot) if path]
    return LoginResult(
        outcome=outcome,
        detail=detail,
        reused_session=reused_session,
        artifacts=tuple(artifacts),
        arm_block=arm_block,
    )


def _signed_in_on_account(page: Any, account: str | None) -> LoginResult | None:
    if not is_account_page(getattr(page, "url", "")):
        return None
    seen = detect_account_email(page)
    if account and seen and seen.casefold() != account.casefold():
        return LoginResult(
            outcome=LoginOutcome.NEEDS_HUMAN,
            detail=(
                f"The profile is signed in as {seen}, not {account}; "
                "use a separate --profile-dir per Google account."
            ),
            reused_session=True,
        )
    return LoginResult(
        outcome=LoginOutcome.OK,
        detail="Existing profile session is signed in; the login form was skipped.",
        reused_session=True,
    )


def verify_session(
    page: Any,
    *,
    state_dir: str | Path | None = None,
    account: str | None = None,
    manual_hint: str | None = None,
    step: int = 1,
    log: Callable[[str], None] = lambda _message: None,
) -> LoginResult:
    """Confirm the seeded profile still reaches the account page, without typing anything."""

    page.goto(ACCOUNT_URL, wait_until="domcontentloaded")
    settle(page)

    signed_in = _signed_in_on_account(page, account)
    if signed_in is not None:
        log("Google session: ok (seeded profile)")
        return signed_in

    outcome = classify_signin(
        getattr(page, "url", ""), visible_text(page), has_captcha_frame=has_captcha(page)
    )
    if outcome is LoginOutcome.BLOCKED_IP:
        return _failure(
            page,
            LoginOutcome.BLOCKED_IP,
            "Google is blocking this machine's IP (unusual-traffic page); the export cannot proceed from here.",
            state_dir=state_dir,
            step=step,
            arm_block=True,
        )

    hint = manual_hint or manual_login_command()
    detail = (
        "The Google profile is not signed in. Sign in once by hand with "
        f"`{hint}`, close Chrome, then rerun with --stage verify."
    )
    return _failure(
        page,
        LoginOutcome.NEEDS_HUMAN,
        detail,
        state_dir=state_dir,
        step=step,
    )


def ensure_signed_in(
    page: Any,
    credentials: Credentials,
    *,
    state_dir: str | Path | None = None,
    account: str | None = None,
    step: int = 1,
    log: Callable[[str], None] = lambda _message: None,
) -> LoginResult:
    """One form-login attempt, then a session verification. Never loops."""

    page.goto(ACCOUNT_URL, wait_until="domcontentloaded")
    settle(page)

    signed_in = _signed_in_on_account(page, account or credentials.email)
    if signed_in is not None:
        log("Google session: reused the existing profile session")
        return signed_in

    page.goto(SIGNIN_URL, wait_until="domcontentloaded")
    settle(page)
    if is_account_page(getattr(page, "url", "")):
        return LoginResult(
            outcome=LoginOutcome.OK,
            detail="Google redirected straight to the account page; no form was needed.",
            reused_session=True,
        )

    outcome = classify_signin(
        getattr(page, "url", ""), visible_text(page), has_captcha_frame=has_captcha(page)
    )
    if outcome in (LoginOutcome.BLOCKED_IP, LoginOutcome.NEEDS_HUMAN):
        detail = (
            "Google is blocking this machine's IP; the export cannot proceed from here."
            if outcome is LoginOutcome.BLOCKED_IP
            else "Google asked for a human step (verification or captcha) before any password was entered."
        )
        return _failure(page, outcome, detail, state_dir=state_dir, step=step, arm_block=True)

    if not fill(page, _email_field(), credentials.email, timeout_ms=15000):
        if find(page, _password_field(), timeout_ms=1500) is None:
            return _failure(
                page,
                LoginOutcome.NEEDS_HUMAN,
                "Google showed a sign-in page without an email field; the layout is not recognized.",
                state_dir=state_dir,
                step=step,
            )
    else:
        click(page, _next_button(), timeout_ms=8000)
        settle(page)

    outcome = classify_signin(
        getattr(page, "url", ""), visible_text(page), has_captcha_frame=has_captcha(page)
    )
    if outcome is LoginOutcome.BAD_PASSWORD:
        return _failure(
            page,
            outcome,
            "Google rejected the account email; check the configured address.",
            state_dir=state_dir,
            step=step,
        )
    if outcome in (LoginOutcome.BLOCKED_IP, LoginOutcome.NEEDS_HUMAN):
        return _failure(
            page,
            outcome,
            "Google required a human step right after the email; stopping instead of retrying.",
            state_dir=state_dir,
            step=step,
            arm_block=True,
        )

    if find(page, _password_field(), timeout_ms=12000) is not None:
        if not fill(page, _password_field(), credentials.password, timeout_ms=8000):
            return _failure(
                page,
                LoginOutcome.NEEDS_HUMAN,
                "The password field disappeared before it could be filled.",
                state_dir=state_dir,
                step=step,
            )
        click(page, _next_button(), timeout_ms=8000)
        settle(page)

    outcome = classify_signin(
        getattr(page, "url", ""), visible_text(page), has_captcha_frame=has_captcha(page)
    )
    if outcome is LoginOutcome.BAD_PASSWORD:
        return _failure(
            page,
            outcome,
            "Google rejected the password. Fix the credential source; this run will not retry.",
            state_dir=state_dir,
            step=step,
        )
    if outcome is LoginOutcome.BLOCKED_IP:
        return _failure(
            page,
            outcome,
            "Google is blocking this machine's IP; the export cannot proceed from here.",
            state_dir=state_dir,
            step=step,
            arm_block=True,
        )

    challenge = detect_challenge(page)
    if challenge == "device":
        return _failure(
            page,
            LoginOutcome.NEEDS_HUMAN,
            "Google requires a phone or device approval for this machine; approve it once by hand, or seed the profile instead.",
            state_dir=state_dir,
            step=step,
            arm_block=True,
        )
    if challenge == "otp":
        code = credentials.otp_now()
        if not code:
            return _failure(
                page,
                LoginOutcome.NEEDS_HUMAN,
                "Google asked for a one-time code but the credential source has no TOTP secret.",
                state_dir=state_dir,
                step=step,
            )
        if not fill(page, _otp_field(), code, timeout_ms=8000):
            return _failure(
                page,
                LoginOutcome.NEEDS_HUMAN,
                "The one-time-code field was not found after Google requested a code.",
                state_dir=state_dir,
                step=step,
            )
        click(page, _next_button(), timeout_ms=8000)
        settle(page)

    outcome = classify_signin(
        getattr(page, "url", ""), visible_text(page), has_captcha_frame=has_captcha(page)
    )
    if outcome is LoginOutcome.BAD_OTP:
        return _failure(
            page,
            outcome,
            "Google rejected the one-time code. Fix the TOTP source; this run will not retry.",
            state_dir=state_dir,
            step=step,
        )

    page.goto(ACCOUNT_URL, wait_until="domcontentloaded")
    settle(page)
    signed_in = _signed_in_on_account(page, account or credentials.email)
    if signed_in is not None:
        log("Google session: ok")
        return signed_in

    final = classify_signin(
        getattr(page, "url", ""), visible_text(page), has_captcha_frame=has_captcha(page)
    )
    if final is LoginOutcome.BLOCKED_IP:
        return _failure(
            page,
            final,
            "Google is blocking this machine's IP; the export cannot proceed from here.",
            state_dir=state_dir,
            step=step,
            arm_block=True,
        )
    if final is LoginOutcome.BAD_OTP:
        return _failure(
            page,
            final,
            "The account page still shows a rejected one-time code.",
            state_dir=state_dir,
            step=step,
        )
    return _failure(
        page,
        LoginOutcome.NEEDS_HUMAN,
        "Sign-in did not reach myaccount.google.com; the remaining step needs a human (verification or captcha).",
        state_dir=state_dir,
        step=step,
        arm_block=True,
    )
