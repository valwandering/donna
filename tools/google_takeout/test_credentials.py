"""Credential sources, TOTP, and redaction — no 1Password and no Google required."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from google_takeout.credentials import (
    CredentialError,
    Credentials,
    EnvSource,
    FileSource,
    OnePasswordSource,
    Redactor,
    build_source,
    redact,
    totp_code,
)

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # ASCII "12345678901234567890"


class FakeOp:
    def __init__(self, values: dict[str, str], returncode: int = 0, stderr: str = "") -> None:
        self.values = values
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[list[str]] = []

    def __call__(self, command, capture_output=True, text=True, timeout=60):
        self.calls.append(list(command))
        joined = " ".join(command)
        output = ""
        if "--otp" in command:
            output = self.values.get("otp", "")
        elif "--fields" in command:
            field = command[command.index("--fields") + 1]
            output = self.values.get(field, "")
        return subprocess.CompletedProcess(command, self.returncode, stdout=output + "\n", stderr=self.stderr)


def test_totp_matches_rfc_6238_vectors():
    assert totp_code(RFC_SECRET, at=59) == "287082"
    assert totp_code(RFC_SECRET, at=1111111109) == "081804"
    uri = f"otpauth://totp/donna:val@example.com?secret={RFC_SECRET}&digits=6&period=30"
    assert totp_code(uri, at=59) == "287082"


def test_env_source_reads_named_variables_and_otp():
    environ = {
        "DONNA_GOOGLE_EMAIL": "val@example.com",
        "DONNA_GOOGLE_PASSWORD": "correct horse battery staple",
        "DONNA_GOOGLE_TOTP_SECRET": RFC_SECRET,
    }
    credentials = EnvSource(environ=environ).fetch()
    assert credentials.email == "val@example.com"
    assert credentials.password == "correct horse battery staple"
    assert credentials.otp_now() == totp_code(RFC_SECRET)


def test_env_source_names_the_missing_variable():
    with pytest.raises(CredentialError, match="DONNA_GOOGLE_PASSWORD"):
        EnvSource(environ={"DONNA_GOOGLE_EMAIL": "val@example.com"}).fetch()


def test_file_source_reads_json_and_rejects_missing_file(tmp_path: Path):
    path = tmp_path / "creds.json"
    path.write_text(json.dumps({"email": "val@example.com", "password": "pw", "totp_secret": RFC_SECRET}))
    credentials = FileSource(path).fetch()
    assert credentials.email == "val@example.com"
    assert credentials.otp_now() == totp_code(RFC_SECRET)

    with pytest.raises(CredentialError, match="not found"):
        FileSource(tmp_path / "missing.json").fetch()


def test_onepassword_source_builds_the_expected_commands():
    runner = FakeOp(
        {
            "password": "s3cret-value",
            "username": "val@example.com",
            "otp": "123456",
        }
    )
    source = OnePasswordSource(item="Google Takeout", vault="Crew", run=runner)
    credentials = source.fetch()

    assert credentials.email == "val@example.com"
    assert credentials.password == "s3cret-value"
    assert credentials.otp_now() == "123456"
    assert runner.calls[0][:3] == ["op", "item", "get"]
    assert "Google Takeout" in runner.calls[0]
    assert "--vault" in runner.calls[0]
    assert "--fields" in runner.calls[0]
    assert "--reveal" in runner.calls[0]
    assert any("--otp" in call for call in runner.calls)


def test_onepassword_failure_does_not_echo_the_password():
    runner = FakeOp({}, returncode=1, stderr="ERROR: authorization failed")
    source = OnePasswordSource(item="Google Takeout", run=runner)
    with pytest.raises(CredentialError) as error:
        source.fetch()
    assert "s3cret" not in str(error.value)
    assert "authorization failed" in str(error.value)


def test_onepassword_requires_an_email_when_the_item_has_no_username():
    runner = FakeOp({"password": "s3cret-value", "otp": "123456"})
    with pytest.raises(CredentialError, match="--account"):
        OnePasswordSource(item="Google Takeout", run=runner).fetch()

    credentials = OnePasswordSource(
        item="Google Takeout", email="val@example.com", run=runner
    ).fetch()
    assert credentials.email == "val@example.com"


def test_credentials_repr_and_redaction_hide_secrets():
    credentials = Credentials(email="val@example.com", password="hunter2", otp=lambda: "123456")
    assert "hunter2" not in repr(credentials)
    assert "hunter2" not in str(credentials)

    redactor = Redactor(["hunter2"])
    message = "op failed for hunter2 with token=abc123 and cookie: session"
    cleaned = redact(message, ["hunter2"])
    assert "hunter2" not in cleaned
    assert "abc123" not in cleaned
    assert "***" in cleaned
    assert "hunter2" not in redactor(message)


def test_build_source_maps_names_and_defaults_to_seeded():
    assert build_source("seeded") is None
    assert isinstance(build_source("env"), EnvSource)
    assert isinstance(build_source("onepassword"), OnePasswordSource)
    assert isinstance(build_source("file", credentials_file="/tmp/creds.json"), FileSource)
    with pytest.raises(CredentialError, match="Unknown credential source"):
        build_source("keychain")
