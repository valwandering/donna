"""Orchestrator behaviour that does not need a browser: plan, status, blocks, handoff."""

from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from google_takeout import run as runner
from google_takeout.errors import EXIT_NEEDS_HUMAN, EXIT_OK
from google_takeout.login import LoginOutcome, LoginResult
from google_takeout.state import PipelineState


def make_paths(tmp_path: Path) -> runner.Paths:
    out = tmp_path / "out"
    return runner.Paths(
        profile=tmp_path / "profile",
        out=out,
        state=out / ".state" / "pipeline.json",
        downloads=out / "downloads",
    )


def make_archive(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Takeout/My Activity/My Activity.json", b"{}" * 1024)
    return path


def test_dry_run_prints_a_coherent_plan_and_touches_nothing(tmp_path: Path, capsys):
    profile = tmp_path / "profile"
    out = tmp_path / "out"
    code = runner.main(
        [
            "--dry-run",
            "--stage",
            "all",
            "--profile-dir",
            str(profile),
            "--out-dir",
            str(out),
            "--account",
            "val@example.com",
        ]
    )
    assert code == EXIT_OK
    text = capsys.readouterr().out
    assert "dry run" in text
    assert "My Activity" in text and "Gemini Apps" in text
    assert "login steps" in text and "export steps" in text and "fetch steps" in text
    assert "downloads page" in text
    assert not profile.exists(), "the dry run must not create the profile"
    assert not out.exists(), "the dry run must not create the out dir"


def test_auth_block_is_written_read_and_expires(tmp_path: Path):
    paths = make_paths(tmp_path)
    shot = tmp_path / "screens" / "step-01-needs-human.png"
    result = LoginResult(
        outcome=LoginOutcome.NEEDS_HUMAN,
        detail="Verify it's you",
        artifacts=(str(shot),),
        arm_block=True,
    )
    runner.write_auth_block(paths, result, "https://accounts.google.com/v3/signin/challenge?token=secret")

    payload = runner.read_auth_block(paths)
    assert payload is not None
    assert payload["class"] == "needs_human"
    assert payload["screenshot_path"] == str(shot)
    assert "secret" not in payload["url"], "query strings (and tokens) are stripped"
    assert runner.active_auth_block(paths, force=False) is not None
    assert runner.active_auth_block(paths, force=True) is None

    expired = dict(payload)
    expired["at"] = "2020-01-01T00:00:00+00:00"
    runner.auth_block_path(paths).write_text(json.dumps(expired))
    assert runner.active_auth_block(paths, force=False) is None


def test_main_refuses_to_retry_while_the_block_is_active(tmp_path: Path, capsys):
    paths = make_paths(tmp_path)
    result = LoginResult(outcome=LoginOutcome.BLOCKED_IP, detail="blocked", arm_block=True)
    runner.write_auth_block(paths, result, "https://accounts.google.com/sorry/index")

    code = runner.main(
        [
            "--stage",
            "verify",
            "--mode",
            "profile",
            "--profile-dir",
            str(paths.profile),
            "--out-dir",
            str(paths.out),
        ]
    )
    assert code == EXIT_NEEDS_HUMAN
    captured = capsys.readouterr()
    assert "Refusing to run" in captured.err
    assert "24h" in captured.err
    assert not paths.profile.exists(), "the refusal happens before Chromium starts"


def test_status_is_one_screen_with_block_export_and_archive(tmp_path: Path, capsys):
    paths = make_paths(tmp_path)
    archive = make_archive(paths.out / "takeout.zip")
    state = PipelineState(
        profile_dir=str(paths.profile),
        out_dir=str(paths.out),
        account="val@example.com",
    )
    state.mark("export", "submitted", confirmation="we'll email you")
    state.archive = str(archive)
    state.save(paths.state)

    result = LoginResult(outcome=LoginOutcome.NEEDS_HUMAN, detail="challenge", arm_block=True)
    runner.write_auth_block(paths, result, "https://accounts.google.com/sorry/index")

    code = runner.main(
        [
            "--stage",
            "status",
            "--no-live",
            "--profile-dir",
            str(paths.profile),
            "--out-dir",
            str(paths.out),
        ]
    )
    assert code == EXIT_OK
    text = capsys.readouterr().out
    assert "profile:" in text
    assert "auth block: needs_human" in text
    assert "export:    requested" in text
    assert "takeout.zip" in text
    assert "session:   not checked" in text
    assert "archive:" in text
    assert "handoff:" in text


def test_handoff_command_uses_chat_import_when_present(tmp_path: Path):
    repo = tmp_path / "repo"
    project = repo / "tools" / "chat_import"
    project.mkdir(parents=True)
    (project / "run.py").write_text("print('import')\n")

    command = runner.handoff_command(Path("/tmp/takeout.zip"), repo)
    assert command is not None
    assert "uv run --project tools/chat_import" in command
    assert "--archive /tmp/takeout.zip" in command

    (project / "run.py").unlink()
    (project / "chat_import").mkdir()
    (project / "chat_import" / "takeout.py").write_text("")
    command = runner.handoff_command(Path("/tmp/takeout.zip"), repo) or ""
    assert "python -m chat_import.takeout --zip /tmp/takeout.zip" in command

    (project / "chat_import" / "takeout.py").unlink()
    (project / "__main__.py").write_text("")
    assert "python -m chat_import" in (runner.handoff_command(Path("/tmp/takeout.zip"), repo) or "")

    (project / "__main__.py").unlink()
    assert runner.handoff_command(Path("/tmp/takeout.zip"), repo) is None


def test_repo_internal_paths_need_gitignore(tmp_path: Path):
    inside = runner.REPO_ROOT / "takeout-scratch"
    paths = runner.Paths(
        profile=inside,
        out=tmp_path / "out",
        state=tmp_path / "out" / ".state" / "pipeline.json",
        downloads=tmp_path / "out" / "downloads",
    )
    problems = runner.location_problems(paths)
    assert problems and "inside the repository" in problems[0]

    clean = runner.Paths(
        profile=tmp_path / "profile",
        out=tmp_path / "out",
        state=tmp_path / "out" / ".state" / "pipeline.json",
        downloads=tmp_path / "out" / "downloads",
    )
    assert runner.location_problems(clean) == []


def test_backup_and_restore_round_trip_on_the_same_machine(tmp_path: Path):
    paths = make_paths(tmp_path)
    (paths.profile / "Default").mkdir(parents=True)
    (paths.profile / "Default" / "Cookies").write_bytes(b"cookie-db")
    (paths.profile / "Cache").mkdir()
    (paths.profile / "Cache" / "big.bin").write_bytes(b"x" * 100)
    backup = tmp_path / "handoffs" / "google-profile.tar.gz"

    code = runner.main(
        [
            "--backup-profile",
            "--backup-target",
            str(backup),
            "--profile-dir",
            str(paths.profile),
            "--out-dir",
            str(paths.out),
        ]
    )
    assert code == EXIT_OK
    assert backup.exists()

    import shutil

    shutil.rmtree(paths.profile)
    code = runner.main(
        [
            "--restore-profile",
            "--force",
            "--backup-target",
            str(backup),
            "--profile-dir",
            str(paths.profile),
            "--out-dir",
            str(paths.out),
        ]
    )
    assert code == EXIT_OK
    assert (paths.profile / "Default" / "Cookies").read_bytes() == b"cookie-db"
    assert not (paths.profile / "Cache").exists(), "volatile caches are left out of the backup"


def test_profile_fingerprint_counts_meaningful_files(tmp_path: Path):
    profile = tmp_path / "profile"
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Cookies").write_bytes(b"12345")
    (profile / "Cache").mkdir()
    (profile / "Cache" / "junk").write_bytes(b"x" * 50)

    facts = runner.profile_fingerprint(profile)
    assert facts["exists"] is True
    assert facts["files"] == 1
    assert facts["bytes"] == 5
