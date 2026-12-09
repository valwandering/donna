"""Resumable pipeline state in ``<out-dir>/.state/pipeline.json``.

The state carries paths, stage outcomes, the last export request time, and the
profile fingerprint. It never carries a password, OTP, cookie, or archive
content, and it is written with owner-only permissions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

STATE_VERSION = 1


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class PipelineState:
    profile_dir: str
    out_dir: str
    account: str | None = None
    stages: dict[str, dict[str, Any]] = field(default_factory=dict)
    archive: str | None = None
    profile: dict[str, Any] | None = None
    last_error: str | None = None
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)

    def mark(self, stage: str, status: str, **fields: Any) -> None:
        record = dict(self.stages.get(stage, {}))
        record.update(fields)
        record["status"] = status
        record["at"] = now_iso()
        self.stages[stage] = record
        self.updated_at = record["at"]

    def status_of(self, stage: str) -> str | None:
        record = self.stages.get(stage) or {}
        status = record.get("status")
        return str(status) if status else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "account": self.account,
            "profile_dir": self.profile_dir,
            "out_dir": self.out_dir,
            "stages": self.stages,
            "archive": self.archive,
            "profile": self.profile,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any], *, profile_dir: str, out_dir: str) -> "PipelineState":
        state = cls(
            profile_dir=str(payload.get("profile_dir") or profile_dir),
            out_dir=str(payload.get("out_dir") or out_dir),
            account=payload.get("account"),
        )
        stages = payload.get("stages")
        if isinstance(stages, dict):
            state.stages = {
                str(key): value for key, value in stages.items() if isinstance(value, dict)
            }
        state.archive = payload.get("archive")
        profile = payload.get("profile")
        state.profile = profile if isinstance(profile, dict) else None
        state.last_error = payload.get("last_error")
        state.created_at = str(payload.get("created_at") or state.created_at)
        state.updated_at = str(payload.get("updated_at") or state.updated_at)
        return state

    @classmethod
    def load(cls, path: str | Path, *, profile_dir: str, out_dir: str) -> "PipelineState":
        state_path = Path(path).expanduser()
        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls(profile_dir=profile_dir, out_dir=out_dir)
        except (OSError, json.JSONDecodeError):
            state = cls(profile_dir=profile_dir, out_dir=out_dir)
            state.last_error = "The previous pipeline state was unreadable; starting fresh."
            return state
        if not isinstance(payload, dict):
            return cls(profile_dir=profile_dir, out_dir=out_dir)
        return cls.from_dict(payload, profile_dir=profile_dir, out_dir=out_dir)

    def save(self, path: str | Path) -> Path:
        state_path = Path(path).expanduser()
        state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"
        temporary = state_path.with_suffix(state_path.suffix + ".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, state_path)
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass
        try:
            state_path.chmod(0o600)
        except OSError:
            pass
        return state_path
