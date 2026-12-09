"""Typed pipeline failures and their process exit codes."""

from __future__ import annotations


EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NEEDS_HUMAN = 2
EXIT_BAD_CREDENTIALS = 3
EXIT_UNEXPECTED_UI = 4
EXIT_TIMEOUT = 5
EXIT_CONFIG = 6


class PipelineError(RuntimeError):
    """Base class for a failure the runner can report in one sentence."""

    exit_code = EXIT_ERROR


class ConfigError(PipelineError):
    exit_code = EXIT_CONFIG


class BrowserError(ConfigError):
    """Chromium or its profile could not be opened."""


class CredentialError(ConfigError):
    """A credential source could not produce the values it promised."""


class UnexpectedUiError(PipelineError):
    """A page did not match any known shape; the dump names what was seen."""

    exit_code = EXIT_UNEXPECTED_UI


class FetchTimeout(PipelineError):
    """The archive email or the download did not arrive in time."""

    exit_code = EXIT_TIMEOUT
