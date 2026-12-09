"""Pluggable credential sources for the Google Takeout pipeline.

A source answers three questions for one named account: the sign-in email, the
password, and (optionally) a fresh TOTP code. Nothing here logs, persists, or
renders a secret in ``repr``; wrap any text that might echo a value in
:func:`redact` before printing it.

Sources are optional. The primary mode is a seeded browser profile that is
already signed in, in which case no source is consulted at all.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
import struct
import subprocess
import time
from typing import Callable, Mapping, Sequence
from urllib.parse import parse_qs, urlparse

from .errors import CredentialError

DEFAULT_ENV_PREFIX = "DONNA_GOOGLE"
DEFAULT_OP_ITEM = "Google Takeout"
DEFAULT_OP_BINARY = "op"
SECRET_MASK = "***"

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Credentials:
    """One account's sign-in values. ``otp`` is called lazily, at challenge time."""

    email: str
    password: str
    otp: Callable[[], str] | None = None

    def otp_now(self) -> str | None:
        if self.otp is None:
            return None
        try:
            return self.otp()
        except Exception as exc:  # pragma: no cover - defensive
            raise CredentialError(f"Could not generate a TOTP code: {type(exc).__name__}") from exc

    def __repr__(self) -> str:
        otp_state = "set" if self.otp is not None else "unset"
        return f"Credentials(email={self.email!r}, password={SECRET_MASK}, otp={otp_state})"

    __str__ = __repr__


class CredentialSource:
    """Protocol-shaped base class; subclasses implement :meth:`fetch`."""

    kind = "base"

    def describe(self) -> str:
        """A safe, secret-free description for logs and the dry-run plan."""

        return self.kind

    def fetch(self) -> Credentials:  # pragma: no cover - interface
        raise NotImplementedError


class Redactor:
    """Masks registered secrets plus common inline secret forms in any text."""

    _INLINE = re.compile(
        r"(?i)\b(password|passwd|otp|code|token|secret|cookie)\b(\s*[=:]\s*)([^\s,;\"'&]+)"
    )

    def __init__(self, secrets: Sequence[str] = ()) -> None:
        self._secrets: list[str] = []
        for value in secrets:
            self.add(value)

    def add(self, value: str | None) -> None:
        if not value:
            return
        if value not in self._secrets:
            self._secrets.append(value)

    def __call__(self, text: str) -> str:
        out = str(text)
        for secret in self._secrets:
            out = out.replace(secret, SECRET_MASK)
        return self._INLINE.sub(r"\1\2" + SECRET_MASK, out)


def redact(text: str, secrets: Sequence[str] = ()) -> str:
    return Redactor(secrets)(text)


def _parse_otp_secret(secret_or_uri: str) -> tuple[bytes, int, int]:
    secret = secret_or_uri.strip()
    digits = 6
    period = 30
    if secret.lower().startswith("otpauth://"):
        parsed = urlparse(secret)
        query = parse_qs(parsed.query)
        secret = (query.get("secret") or [""])[0]
        digits = int((query.get("digits") or ["6"])[0])
        period = int((query.get("period") or ["30"])[0])
    cleaned = re.sub(r"[\s-]", "", secret).upper()
    if not cleaned:
        raise CredentialError("The TOTP secret is empty.")
    padding = "=" * ((8 - len(cleaned) % 8) % 8)
    try:
        key = base64.b32decode(cleaned + padding, casefold=True)
    except Exception as exc:
        raise CredentialError("The TOTP secret is not valid base32.") from exc
    return key, digits, period


def totp_code(secret_or_uri: str, at: float | None = None) -> str:
    """RFC 6238 TOTP from a base32 secret or an ``otpauth://`` URI."""

    key, digits, period = _parse_otp_secret(secret_or_uri)
    counter = int((time.time() if at is None else at) // period)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**digits)).zfill(digits)


class EnvSource(CredentialSource):
    """Local testing source: ``<PREFIX>_EMAIL``, ``<PREFIX>_PASSWORD``, optional ``<PREFIX>_TOTP_SECRET``."""

    kind = "env"

    def __init__(
        self,
        prefix: str = DEFAULT_ENV_PREFIX,
        email: str | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.prefix = prefix.rstrip("_")
        self.email = email
        self.environ = environ if environ is not None else os.environ

    def describe(self) -> str:
        return f"EnvSource(prefix={self.prefix!r})"

    def fetch(self) -> Credentials:
        email = self.email or self.environ.get(f"{self.prefix}_EMAIL")
        password = self.environ.get(f"{self.prefix}_PASSWORD")
        totp_secret = self.environ.get(f"{self.prefix}_TOTP_SECRET")
        missing = [
            name
            for name, value in (
                (f"{self.prefix}_EMAIL", email),
                (f"{self.prefix}_PASSWORD", password),
            )
            if not value
        ]
        if missing:
            raise CredentialError(
                "Missing environment variable(s): " + ", ".join(missing) + "."
            )
        if not _EMAIL_RE.match(email or ""):
            raise CredentialError("The configured account email does not look like an email address.")
        otp = (lambda: totp_code(totp_secret)) if totp_secret else None
        return Credentials(email=email, password=password, otp=otp)


class FileSource(CredentialSource):
    """Escape hatch for a JSON file: ``{email, password, totp_secret}``."""

    kind = "file"

    def __init__(self, path: str | Path, email: str | None = None) -> None:
        self.path = Path(path).expanduser()
        self.email = email

    def describe(self) -> str:
        return f"FileSource(path={self.path})"

    def fetch(self) -> Credentials:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise CredentialError(f"Credentials file not found: {self.path}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise CredentialError(f"Credentials file could not be read: {type(exc).__name__}") from exc
        email = self.email or payload.get("email")
        password = payload.get("password")
        if not email or not password:
            raise CredentialError(
                f"Credentials file {self.path} must contain non-empty 'email' and 'password'."
            )
        secret = payload.get("totp_secret") or payload.get("otp_secret")
        otp = (lambda: totp_code(secret)) if secret else None
        return Credentials(email=email, password=password, otp=otp)


class OnePasswordSource(CredentialSource):
    """Reads password and TOTP from a 1Password item through the ``op`` CLI."""

    kind = "onepassword"

    def __init__(
        self,
        item: str = DEFAULT_OP_ITEM,
        vault: str | None = None,
        email: str | None = None,
        op_binary: str = DEFAULT_OP_BINARY,
        run: Callable[..., subprocess.CompletedProcess] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.item = item
        self.vault = vault
        self.email = email
        self.op_binary = op_binary
        self._run = run or subprocess.run
        self.environ = environ if environ is not None else os.environ

    def describe(self) -> str:
        vault = f", vault={self.vault!r}" if self.vault else ""
        return f"OnePasswordSource(item={self.item!r}{vault})"

    def _op(self, args: Sequence[str]) -> str:
        command = [self.op_binary, *args]
        try:
            proc = self._run(command, capture_output=True, text=True, timeout=60)
        except FileNotFoundError as exc:
            raise CredentialError(
                "The 1Password CLI 'op' is not installed; run tools/google_takeout/bootstrap.sh "
                "or use the seeded-profile mode."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise CredentialError("The 1Password CLI timed out after 60 seconds.") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            reason = detail[-1] if detail else f"exit {proc.returncode}"
            raise CredentialError(
                f"1Password CLI failed for item {self.item!r}: {redact(reason)[:200]}"
            )
        return (proc.stdout or "").strip()

    def _field(self, field: str) -> str:
        args = ["item", "get", self.item]
        if self.vault:
            args += ["--vault", self.vault]
        args += ["--fields", field, "--reveal"]
        return self._op(args)

    def fetch(self) -> Credentials:
        password = self._field("password")
        if not password:
            raise CredentialError(f"1Password item {self.item!r} has an empty password field.")
        email = self.email
        if not email:
            try:
                email = self._field("username")
            except CredentialError:
                email = ""
        if not email:
            raise CredentialError(
                "Pass --account <email> (the 1Password item has no readable username field)."
            )
        otp_args = ["item", "get", self.item]
        if self.vault:
            otp_args += ["--vault", self.vault]
        otp_args += ["--otp"]

        def current_otp() -> str | None:
            try:
                return self._op(otp_args) or None
            except CredentialError:
                return None

        return Credentials(email=email, password=password, otp=current_otp)


def build_source(
    kind: str,
    *,
    email: str | None = None,
    op_item: str = DEFAULT_OP_ITEM,
    op_vault: str | None = None,
    credentials_file: str | Path | None = None,
    env_prefix: str = DEFAULT_ENV_PREFIX,
    op_binary: str = DEFAULT_OP_BINARY,
) -> CredentialSource | None:
    """Return the configured source, or ``None`` for the seeded-profile mode."""

    normalized = (kind or "seeded").strip().lower()
    if normalized in {"seeded", "none", "profile"}:
        return None
    if normalized == "onepassword":
        return OnePasswordSource(item=op_item, vault=op_vault, email=email, op_binary=op_binary)
    if normalized == "env":
        return EnvSource(prefix=env_prefix, email=email)
    if normalized == "file":
        if not credentials_file:
            raise CredentialError("--credentials file requires --credentials-file PATH.")
        return FileSource(path=credentials_file, email=email)
    raise CredentialError(
        f"Unknown credential source {kind!r}; use seeded, onepassword, env, or file."
    )


def build_credentials(
    kind: str,
    *,
    email: str | None = None,
    op_item: str = DEFAULT_OP_ITEM,
    op_vault: str | None = None,
    credentials_file: str | Path | None = None,
    env_prefix: str = DEFAULT_ENV_PREFIX,
    op_binary: str = DEFAULT_OP_BINARY,
) -> Credentials | None:
    source = build_source(
        kind,
        email=email,
        op_item=op_item,
        op_vault=op_vault,
        credentials_file=credentials_file,
        env_prefix=env_prefix,
        op_binary=op_binary,
    )
    return None if source is None else source.fetch()
