"""Shared test fixtures: resolve UI waits instantly and never touch the network."""

from __future__ import annotations

import pytest

import google_takeout.ui as ui


@pytest.fixture(autouse=True)
def fast_clock(monkeypatch: pytest.MonkeyPatch):
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0
        return now[0]

    monkeypatch.setattr(ui, "clock", clock)
    return clock
