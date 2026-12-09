"""Resumable orchestrator for the zero-click Google Takeout pipeline.

Typical operator flow, attach-first:

    # the managed Chrome on this machine already holds the Google session; the
    # pipeline attaches to it over CDP and never launches or closes a browser
    uv run --project tools/google_takeout python -m google_takeout.run --stage verify
    uv run --project tools/google_takeout python -m google_takeout.run --stage export --resume
    uv run --project tools/google_takeout python -m google_takeout.run --stage fetch --resume

``--mode profile`` is the fallback: it launches its own Chrome on a persistent
profile, which only survives on a machine that also runs a visible desktop.

Stages share one browser session, so a killed run resumes against the same
session instead of starting over.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from typing import Any, Sequence

from .archive import ArchiveValidationError, describe_archive, validate_archive
from .attach import (
    DEFAULT_CDP_URL,
    open_attached_session,
    probe_endpoint,
    resolve_cdp_url,
    save_attached_download,
    verify_attached_session,
)
from .browser import (
    DEFAULT_OUT_DIR,
    DEFAULT_PROFILE_DIR,
    FINGERPRINT_SKIP_DIRS,
    BrowserError,
    human_bytes,
    manual_login_command,
    open_session,
    profile_fingerprint,
    sanitize_url,
)
from .credentials import (
    DEFAULT_ENV_PREFIX,
    DEFAULT_OP_ITEM,
    CredentialError,
    Redactor,
    build_source,
)
from .downloads import (
    ArchiveRow,
    click_row_download,
    read_archive_rows,
    save_download,
    wait_for_ready_archive,
)
from .errors import (
    EXIT_BAD_CREDENTIALS,
    EXIT_CONFIG,
    EXIT_NEEDS_HUMAN,
    EXIT_OK,
    EXIT_UNEXPECTED_UI,
    ConfigError,
    PipelineError,
    UnexpectedUiError,
)
from .gmail import DEFAULT_QUERY, download_archive, wait_for_archive_email
from .login import LoginOutcome, LoginResult, ensure_signed_in, verify_session
from .state import PipelineState, now_iso
from .takeout import EXPORT_STEPS, ExportPlan, create_export

REPO_ROOT = Path(__file__).resolve().parents[3]
STATE_RELATIVE = Path(".state") / "pipeline.json"
AUTH_BLOCK_FILENAME = "google_auth_blocked.json"
AUTH_BLOCK_TTL_HOURS = 24
DEFAULT_BACKUP_TARGET = (
    Path.home() / ".capy" / "drive" / "captain-captain" / "handoffs" / "google-profile.tar.gz"
)

ATTACH_STEPS = (
    "Attach to the machine's managed Chrome over CDP; never launch or close a browser.",
    "Open our own tab on https://myaccount.google.com and classify the session.",
    "ok → continue; signed out, challenge, consent, or wrong account → one sentence and stop.",
    "No credential is typed: the human signs in on the visible desktop and the next run sees it.",
)

LOGIN_STEPS = (
    "Open the persistent profile in real google-chrome, headed (Xvfb on this VM).",
    "Load https://myaccount.google.com and classify the session.",
    "Seeded mode: ok → continue; a challenge → one sentence, a screenshot, and stop.",
    "Credential mode: fill email, password, and one TOTP code — a single attempt, never a loop.",
)

FETCH_STEPS = (
    "Reload https://takeout.google.com/settings/takeout/downloads with backoff.",
    "A row that is still being created is reported and polled, not treated as success.",
    "A ready row's download control is clicked and the file lands in <out-dir>/downloads.",
    "Fallback: open Gmail in the same profile, search from:(google) subject:(Your Google data), click the link.",
    "Validate the archive (zip/tar/gzip magic bytes and a readable first member).",
)

MODE_HELP = {
    "attach": "attach to the machine's managed Chrome over CDP (default; never launched or closed here)",
    "profile": "launch our own Chrome on --profile-dir (fallback; needs a visible desktop)",
}

STAGE_HELP = {
    "all": "login/verify → export → fetch",
    "login": "sign in with the configured credential source (optional path)",
    "verify": "check the seeded profile session; no credentials, no typing",
    "export": "create the Takeout export in the signed-in profile",
    "fetch": "poll the downloads page (Gmail fallback), download and validate the archive",
    "status": "one screen: profile, session, auth block, last export, archive",
}


@dataclass(frozen=True)
class Paths:
    profile: Path
    out: Path
    state: Path
    downloads: Path

    @property
    def screens(self) -> Path:
        return self.out / ".state" / "screens"


@dataclass
class Context:
    args: argparse.Namespace
    paths: Paths
    state: PipelineState
    say: Any
    redactor: Redactor
    mode: str = "attach"
    cdp_url: str | None = None
    saver: Any = save_download


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m google_takeout.run",
        description="Zero-click Google Takeout export and archive retrieval for donna.",
    )
    parser.add_argument("--stage", choices=sorted(STAGE_HELP), default="all", help=STAGE_HELP["all"])
    parser.add_argument("--mode", choices=sorted(MODE_HELP), default="attach", help=MODE_HELP["attach"])
    parser.add_argument(
        "--cdp-url",
        default=None,
        help=f"DevTools endpoint of the managed Chrome (default {DEFAULT_CDP_URL}; env DONNA_CDP_URL)",
    )
    parser.add_argument("--profile-dir", default=str(DEFAULT_PROFILE_DIR))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--account", default=None, help="Google account email for verification")
    parser.add_argument(
        "--credentials",
        choices=("seeded", "onepassword", "env", "file"),
        default="seeded",
        help="seeded profile (default) or an optional form-login credential source",
    )
    parser.add_argument("--seeded", action="store_true", help="alias for --credentials seeded")
    parser.add_argument("--op-item", default=DEFAULT_OP_ITEM)
    parser.add_argument("--op-vault", default=None)
    parser.add_argument("--credentials-file", default=None)
    parser.add_argument("--env-prefix", default=DEFAULT_ENV_PREFIX)
    parser.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    parser.add_argument("--resume", action="store_true", help="continue from <out-dir>/.state/pipeline.json")
    parser.add_argument("--verify-persistence", action="store_true", help="record/compare profile facts")
    parser.add_argument("--force", action="store_true", help="override the 24h auth block and restore prompt")
    parser.add_argument("--size", default="2 GB", help="preferred archive size, or omit for largest")
    parser.add_argument(
        "--products",
        default="My Activity,Gemini Apps,Gemini",
        help="comma-separated activity products, most important first",
    )
    parser.add_argument(
        "--fetch-source",
        choices=("auto", "downloads", "gmail"),
        default="auto",
        help="downloads page (default), Gmail only, or downloads then Gmail",
    )
    parser.add_argument("--search-query", default=DEFAULT_QUERY)
    parser.add_argument("--ready-timeout", type=int, default=21600, help="downloads-page horizon (6h)")
    parser.add_argument("--email-wait-timeout", type=int, default=900, help="Gmail fallback horizon")
    parser.add_argument("--poll-seconds", type=int, default=120)
    parser.add_argument("--poll-max-seconds", type=int, default=300)
    parser.add_argument("--download-timeout", type=int, default=900)
    parser.add_argument("--chrome-path", default=None)
    parser.add_argument("--no-live", action="store_true", help="status: skip the browser session check")
    parser.add_argument("--backup-profile", action="store_true", help="tar the profile into the Captain Drive")
    parser.add_argument("--restore-profile", action="store_true", help="restore the profile from the backup tar")
    parser.add_argument("--backup-target", default=str(DEFAULT_BACKUP_TARGET))
    parser.add_argument(
        "--allow-repo-paths",
        action="store_true",
        help="permit profile/out dirs inside the repository even when not gitignored",
    )
    browser = parser.add_mutually_exclusive_group()
    browser.add_argument("--headed", dest="headed", action="store_true", default=True)
    browser.add_argument("--headless", dest="headed", action="store_false")
    return parser


def resolve_mode(args: argparse.Namespace) -> str:
    return str(getattr(args, "mode", "attach") or "attach")


def stage_page(session: Any, label: str) -> Any:
    """One tab per stage: attach mode must be able to close exactly what it opened."""

    opener = getattr(session, "new_tab", None)
    return opener(label) if callable(opener) else session.page


def resolve_paths(args: argparse.Namespace) -> Paths:
    profile = Path(args.profile_dir).expanduser()
    out = Path(args.out_dir).expanduser()
    return Paths(
        profile=profile,
        out=out,
        state=out / STATE_RELATIVE,
        downloads=out / "downloads",
    )


def _gitignored(path: Path, repo_root: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "check-ignore", "-q", "--no-index", "--", str(path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def location_problems(
    paths: Paths, *, repo_root: Path = REPO_ROOT, include_profile: bool = True
) -> list[str]:
    problems: list[str] = []
    candidates = [("profile dir", paths.profile)] if include_profile else []
    for label, path in (*candidates, ("out dir", paths.out)):
        try:
            path.resolve().relative_to(repo_root.resolve())
        except ValueError:
            continue
        if _gitignored(path, repo_root):
            continue
        problems.append(
            f"{label} {path} is inside the repository and not gitignored; "
            "move it under ~/.capy/work or add the path to .gitignore."
        )
    return problems


def build_plan(args: argparse.Namespace) -> ExportPlan:
    products = tuple(item.strip() for item in str(args.products).split(",") if item.strip())
    if not products:
        products = ("My Activity", "Gemini Apps", "Gemini")
    return ExportPlan(
        products=products,
        size=args.size or None,
        file_type=".zip",
        frequency="Export once",
        delivery="Send download link via email",
    )


def describe_source(args: argparse.Namespace) -> str:
    try:
        source = build_source(
            args.credentials,
            email=args.account,
            op_item=args.op_item,
            op_vault=args.op_vault,
            credentials_file=args.credentials_file,
            env_prefix=args.env_prefix,
        )
    except CredentialError as exc:
        return f"misconfigured ({exc})"
    if source is None:
        return "seeded browser profile (no credential login)"
    op_state = "present" if shutil.which("op") else "missing"
    return f"{source.describe()}; op CLI {op_state}"


def print_plan(args: argparse.Namespace, paths: Paths) -> None:
    plan = build_plan(args)
    mode = resolve_mode(args)
    print("Plan — dry run (no browser, no credentials fetched, no Google calls)")
    print(f"  stage:        {args.stage} ({STAGE_HELP[args.stage]})")
    print(f"  mode:         {mode} — {MODE_HELP[mode]}")
    if mode == "attach":
        print(f"  cdp url:      {resolve_cdp_url(args.cdp_url)} (attached, never launched or closed)")
    print(f"  account:      {args.account or '(whatever the signed-in session holds)'}")
    print(f"  credentials:  {describe_source(args) if mode == 'profile' else 'none (sign in on the visible desktop)'}")
    profile_state = "exists" if paths.profile.exists() else "absent"
    out_state = "exists" if paths.out.exists() else "absent"
    print(f"  profile dir:  {paths.profile} [{profile_state}]"
          + (" (unused in attach mode)" if mode == "attach" else ""))
    print(f"  out dir:      {paths.out} [{out_state}]")
    print(f"  download dir: {paths.downloads}")
    print(f"  export:       {plan.describe()}")
    if mode == "attach":
        print("  browser:      the machine's managed Chrome over CDP; our own tab per stage")
    else:
        print(
            f"  browser:      {'headed' if args.headed else 'headless (not recommended)'}, "
            "real google-chrome, persistent profile"
        )
    print(f"  fetch:        {args.fetch_source}; downloads page for {args.ready_timeout}s, "
          f"Gmail fallback for {args.email_wait_timeout}s")
    block = read_auth_block(paths)
    if block:
        print(f"  auth block:   {block.get('class')} at {block.get('at')} (24h; --force overrides)")
    print("  login steps:")
    for step in ATTACH_STEPS if mode == "attach" else LOGIN_STEPS:
        print(f"    - {step}")
    if args.stage in {"all", "export"}:
        print("  export steps:")
        for step in EXPORT_STEPS:
            print(f"    {step.index}. {step.summary}")
    if args.stage in {"all", "fetch"}:
        print("  fetch steps:")
        for step in FETCH_STEPS:
            print(f"    - {step}")
    problems = location_problems(paths, include_profile=mode == "profile")
    if problems:
        print("  WARNING:")
        for problem in problems:
            print(f"    - {problem}")


def authenticate(page: Any, ctx: Context, *, allow_form_login: bool) -> Any:
    args, paths, state, say = ctx.args, ctx.paths, ctx.state, ctx.say
    if ctx.mode == "attach":
        result = verify_attached_session(
            page,
            state_dir=paths.screens,
            account=state.account or args.account,
            log=say,
        )
        state.mark(
            "login",
            result.outcome.value,
            detail=ctx.redactor(result.detail),
            reused_session=result.reused_session,
            artifacts=list(result.artifacts),
            mode="attach",
            kind=result.kind,
            email=result.email,
        )
        if result.ok:
            clear_auth_block(paths)
        else:
            state.last_error = ctx.redactor(result.detail)
        state.save(paths.state)
        return result

    credentials = None
    if allow_form_login and args.credentials != "seeded":
        source = build_source(
            args.credentials,
            email=args.account,
            op_item=args.op_item,
            op_vault=args.op_vault,
            credentials_file=args.credentials_file,
            env_prefix=args.env_prefix,
        )
        assert source is not None
        credentials = source.fetch()
        ctx.redactor.add(credentials.password)
    if credentials is None:
        result = verify_session(
            page,
            state_dir=paths.screens,
            account=state.account or args.account,
            manual_hint=manual_login_command(paths.profile),
            log=say,
        )
    else:
        result = ensure_signed_in(
            page,
            credentials,
            state_dir=paths.screens,
            account=state.account or args.account,
            log=say,
        )
    state.mark(
        "login",
        result.outcome.value,
        detail=ctx.redactor(result.detail),
        reused_session=result.reused_session,
        artifacts=list(result.artifacts),
    )
    if result.ok:
        clear_auth_block(paths)
    elif result.arm_block:
        write_auth_block(paths, result, getattr(page, "url", ""))
    if result.outcome is not LoginOutcome.OK:
        state.last_error = ctx.redactor(result.detail)
    state.save(paths.state)
    return result


def auth_exit_code(result: LoginResult) -> int:
    if result.outcome in (LoginOutcome.BAD_PASSWORD, LoginOutcome.BAD_OTP):
        return EXIT_BAD_CREDENTIALS
    return EXIT_NEEDS_HUMAN


def auth_block_path(paths: Paths) -> Path:
    return paths.out / ".state" / AUTH_BLOCK_FILENAME


def read_auth_block(paths: Paths) -> dict[str, Any] | None:
    try:
        payload = json.loads(auth_block_path(paths).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def active_auth_block(paths: Paths, *, force: bool) -> dict[str, Any] | None:
    if force:
        return None
    payload = read_auth_block(paths)
    if not payload:
        return None
    try:
        stamped = datetime.fromisoformat(str(payload.get("at")))
    except (TypeError, ValueError):
        return None
    if stamped.tzinfo is None:
        stamped = stamped.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - stamped < timedelta(hours=AUTH_BLOCK_TTL_HOURS):
        return payload
    return None


def write_auth_block(paths: Paths, result: LoginResult, page_url: str) -> None:
    screenshot = next((item for item in result.artifacts if item.endswith(".png")), None)
    payload = {
        "class": result.outcome.value,
        "url": sanitize_url(page_url),
        "screenshot_path": screenshot,
        "at": now_iso(),
    }
    target = auth_block_path(paths)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = target.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
    try:
        target.chmod(0o600)
    except OSError:
        pass


def clear_auth_block(paths: Paths) -> None:
    try:
        auth_block_path(paths).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def find_latest_archive(out: Path) -> Path | None:
    candidates: list[Path] = []
    for pattern in ("*.zip", "*.tgz", "*.tar.gz"):
        candidates.extend(path for path in out.glob(pattern) if path.is_file())
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def handoff_command(archive: Path, repo_root: Path = REPO_ROOT) -> str | None:
    project = repo_root / "tools" / "chat_import"
    if not project.exists():
        return None
    relative = project.relative_to(repo_root)
    quoted = f'"{archive}"' if " " in str(archive) else str(archive)
    if (project / "run.py").exists():
        return f"uv run --project {relative} python {relative}/run.py --archive {quoted}"
    if (project / "chat_import" / "takeout.py").exists():
        return f"uv run --project {relative} python -m chat_import.takeout --zip {quoted}"
    if (project / "__main__.py").exists():
        return f"uv run --project {relative} python -m chat_import --archive {quoted}"
    return None


def report_persistence(ctx: Context, *, verify: bool) -> None:
    args, paths, state, say = ctx.args, ctx.paths, ctx.state, ctx.say
    fingerprint = profile_fingerprint(paths.profile)
    previous = state.profile or {}
    if verify:
        if previous:
            unchanged = (
                previous.get("files") == fingerprint.get("files")
                and previous.get("bytes") == fingerprint.get("bytes")
            )
            say(
                "profile persistence: "
                + ("unchanged" if unchanged else "changed")
                + f" since {previous.get('recorded_at', 'the last run')} "
                + f"({previous.get('files', 0)} → {fingerprint.get('files', 0)} files, "
                + f"{human_bytes(int(previous.get('bytes', 0)))} → "
                + f"{human_bytes(int(fingerprint.get('bytes', 0)))})"
            )
        else:
            say(
                "profile persistence: recorded the first fingerprint "
                f"({fingerprint.get('files', 0)} files, "
                f"{human_bytes(int(fingerprint.get('bytes', 0)))})"
            )
    record = dict(fingerprint)
    record["path"] = str(paths.profile)
    record["recorded_at"] = now_iso()
    state.profile = record


def backup_profile(profile: Path, target: Path, say: Any) -> int:
    if not profile.exists():
        raise ConfigError(f"There is no profile at {profile} to back up.")
    if not any(profile.iterdir()):
        raise ConfigError(f"The profile at {profile} is empty.")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    with tarfile.open(temporary, "w:gz") as archive:
        archive.add(profile, arcname=profile.name, filter=_skip_cache_members)
    os.replace(temporary, target)
    say(f"profile backup: {target} ({human_bytes(target.stat().st_size)})")
    say(
        "note: Google binds this session to this VM's hardware key; restoring it on a "
        "different machine will not sign in. It is useful after a crash on the same VM."
    )
    return EXIT_OK


def _skip_cache_members(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if any(part in FINGERPRINT_SKIP_DIRS for part in Path(member.name).parts):
        return None
    return member


def _safe_member(member: tarfile.TarInfo, root: str) -> bool:
    name = member.name
    if name.startswith("/") or ".." in Path(name).parts:
        return False
    return name == root or name.startswith(root + "/")


def restore_profile(profile: Path, target: Path, say: Any, *, force: bool) -> int:
    if not target.exists():
        raise ConfigError(f"No profile backup at {target}; create one with --backup-profile.")
    if profile.exists() and any(profile.iterdir()) and not force:
        raise ConfigError(
            f"A profile already exists at {profile}; move it aside or pass --force to replace it."
        )
    profile.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(target) as archive:
        members = [member for member in archive.getmembers() if _safe_member(member, profile.name)]
        if not members:
            raise ConfigError(f"{target} does not contain a {profile.name}/ profile.")
        try:
            archive.extractall(profile.parent, members=members, filter="data")
        except TypeError:  # pragma: no cover - Python < 3.11.4
            archive.extractall(profile.parent, members=members)
    say(f"profile restore: {profile} from {target}")
    say(
        "note: a restored session only works on the machine that created it; if it does not "
        "resolve myaccount.google.com, sign in once again by hand."
    )
    return EXIT_OK


def print_status(args: argparse.Namespace, paths: Paths) -> int:
    mode = resolve_mode(args)
    cdp_url = resolve_cdp_url(args.cdp_url)
    state = PipelineState.load(
        paths.state, profile_dir=str(paths.profile), out_dir=str(paths.out)
    )
    fingerprint = profile_fingerprint(paths.profile)
    print("Google Takeout pipeline status")
    reachable = False
    endpoint_detail = ""
    if mode == "attach":
        reachable, endpoint_detail = probe_endpoint(cdp_url)
        print("  mode:      attach — the machine's managed Chrome over CDP")
        print(
            f"  cdp:       {cdp_url}  reachable: {'yes' if reachable else 'no'}"
            f" ({endpoint_detail})"
        )
        print(f"  profile:   {paths.profile}  (unused in attach mode; --mode profile launches it)")
    else:
        print("  mode:      profile — self-launched Chrome on a persistent profile")
        exists = "yes" if fingerprint.get("exists") else "no"
        print(
            f"  profile:   {paths.profile}  exists: {exists}"
            + (
                f"  files: {fingerprint.get('files', 0)}  size: "
                f"{human_bytes(int(fingerprint.get('bytes', 0)))}  mtime: {fingerprint.get('mtime')}"
                if fingerprint.get("exists")
                else ""
            )
        )
    print(f"  account:   {state.account or args.account or '(unknown)'}")

    block = read_auth_block(paths)
    if block:
        print(
            f"  auth block: {block.get('class')} at {block.get('at')} — "
            f"no retries for {AUTH_BLOCK_TTL_HOURS}h unless --force; "
            f"screenshot {block.get('screenshot_path') or 'none'}"
        )
    else:
        print("  auth block: none")

    session_state = "not checked"
    exit_code = EXIT_OK
    if not args.no_live and mode == "attach":
        if not reachable:
            session_state = f"could not be checked ({cdp_url}: {endpoint_detail})"
        else:
            try:
                with open_attached_session(cdp_url, paths.out) as session:
                    result = verify_attached_session(
                        session.new_tab("status"),
                        state_dir=paths.screens,
                        account=state.account or args.account,
                    )
                if result.ok:
                    session_state = f"valid ({result.detail})"
                else:
                    session_state = f"NOT valid ({result.kind}) — {result.detail}"
                    exit_code = auth_exit_code(result)
            except PipelineError as exc:
                session_state = f"could not be checked ({exc})"
    elif not args.no_live and fingerprint.get("exists"):
        try:
            with open_session(
                paths.profile,
                paths.out,
                headless=not args.headed,
                chrome_path=args.chrome_path,
            ) as session:
                result = verify_session(
                    session.page,
                    state_dir=paths.screens,
                    account=state.account or args.account,
                    manual_hint=manual_login_command(paths.profile),
                )
            if result.ok:
                session_state = "valid (myaccount.google.com opened in the seeded profile)"
            else:
                session_state = f"NOT valid ({result.outcome.value}) — {result.detail}"
                exit_code = auth_exit_code(result)
        except PipelineError as exc:
            session_state = f"could not be checked ({exc})"

    print(f"  session:   {session_state}")
    export = state.stages.get("export") or {}
    print(
        "  export:    "
        + (f"requested {export.get('at')} ({export.get('status')})" if export else "not requested yet")
    )
    archive = Path(state.archive) if state.archive else find_latest_archive(paths.out)
    if archive and archive.exists():
        print(f"  archive:   {archive}  ({describe_archive(archive)})")
        handoff = handoff_command(archive)
        print(f"  handoff:   {handoff or 'tools/chat_import is not on this branch'}")
    else:
        print("  archive:   none yet")
    if state.last_error:
        print(f"  last error: {state.last_error}")
    return exit_code


def _report_login_failure(ctx: Context, result: Any) -> int:
    ctx.say(result.detail)
    if getattr(result, "email", None):
        ctx.say(f"signed in as: {result.email}")
    for artifact in result.artifacts:
        ctx.say(f"artifact: {artifact}")
    block = read_auth_block(ctx.paths)
    if block and result.arm_block:
        ctx.say(
            f"auth block: recorded ({block.get('class')}); no retries for {AUTH_BLOCK_TTL_HOURS}h "
            "unless --force."
        )
    return auth_exit_code(result)


def _fetch_from_downloads(ctx: Context, page: Any) -> Path:
    args, paths, state, say = ctx.args, ctx.paths, ctx.state, ctx.say

    def on_poll(detail: str) -> None:
        state.mark("fetch", "waiting", detail=detail)
        state.save(paths.state)

    row: ArchiveRow = wait_for_ready_archive(
        page,
        timeout_s=args.ready_timeout,
        poll_s=args.poll_seconds,
        poll_max_s=args.poll_max_seconds,
        state_dir=paths.screens,
        log=say,
        on_poll=on_poll,
    )
    say(f"takeout: ready archive on the downloads page ({row.name})")
    return ctx.saver(
        page,
        lambda: click_row_download(page, row),
        paths.downloads,
        timeout_s=args.download_timeout,
        log=say,
    )


def _fetch_from_gmail(ctx: Context, page: Any) -> Path:
    args, paths, say = ctx.args, ctx.paths, ctx.say
    email = wait_for_archive_email(
        page,
        query=args.search_query,
        timeout_s=args.email_wait_timeout,
        poll_s=args.poll_seconds,
        state_dir=paths.screens,
        log=say,
    )
    link = email.download_link
    if link is None:
        raise UnexpectedUiError(
            "The Takeout email is marked ready but no download link was found in it."
        )
    say("gmail: ready email found; starting the download")
    return download_archive(
        page,
        link,
        paths.downloads,
        timeout_s=args.download_timeout,
        log=say,
        save=ctx.saver,
    )


def execute_stages(session: Any, ctx: Context) -> int:
    args, paths, state, say = ctx.args, ctx.paths, ctx.state, ctx.say
    plan = build_plan(args)
    verified = False

    if args.stage in {"all", "login", "verify"}:
        skip = (
            args.resume
            and args.stage == "all"
            and state.status_of("login") == LoginOutcome.OK.value
        )
        if skip:
            say("login: already verified in the pipeline state; skipping")
            verified = True
        else:
            if args.verify_persistence and ctx.mode == "profile":
                report_persistence(ctx, verify=True)
            page = stage_page(session, "verify")
            result = authenticate(page, ctx, allow_form_login=args.stage != "verify")
            if not result.ok:
                return _report_login_failure(ctx, result)
            verified = True
            if args.verify_persistence and ctx.mode == "profile":
                say(
                    "profile persistence: session still resolves myaccount.google.com "
                    f"after the fingerprint check ({state.profile.get('files', 0)} files)"
                )

    if args.stage in {"all", "export", "fetch"} and not verified:
        result = authenticate(stage_page(session, "verify"), ctx, allow_form_login=False)
        if not result.ok:
            return _report_login_failure(ctx, result)
        verified = True

    if args.stage in {"all", "export"}:
        if args.resume and state.status_of("export") == "submitted" and args.stage == "all":
            say(f"export: already submitted at {state.stages['export'].get('at')}; skipping")
        else:
            result = create_export(stage_page(session, "export"), plan, str(paths.screens.parent), log=say)
            state.mark(
                "export",
                "submitted",
                confirmation=result.confirmation,
                plan=plan.describe(),
            )
            state.save(paths.state)
            say(
                "export requested; Google will email the download link and list it on the "
                "downloads page (usually minutes to hours). Check with --stage fetch --resume."
            )

    if args.stage in {"all", "fetch"}:
        existing = Path(state.archive) if state.archive else None
        if (
            args.resume
            and state.status_of("fetch") == "downloaded"
            and existing is not None
            and existing.exists()
        ):
            say(f"fetch: already downloaded {existing}")
            archive = existing
        else:
            page = stage_page(session, "fetch")
            if args.fetch_source == "gmail":
                archive = _fetch_from_gmail(ctx, page)
            elif args.fetch_source == "downloads":
                archive = _fetch_from_downloads(ctx, page)
            else:
                try:
                    archive = _fetch_from_downloads(ctx, page)
                except PipelineError as exc:
                    say(f"takeout: downloads page did not yield the archive ({exc}); trying Gmail")
                    archive = _fetch_from_gmail(ctx, page)
            try:
                info = validate_archive(archive)
            except ArchiveValidationError as exc:
                state.mark("fetch", "invalid", detail=str(exc), archive=str(archive))
                state.save(paths.state)
                raise UnexpectedUiError(f"Downloaded file is not a usable archive: {exc}") from exc
            state.mark(
                "fetch",
                "downloaded",
                archive=str(archive),
                bytes=info.bytes,
                kind=info.kind,
                members=info.members,
            )
            state.archive = str(archive)
            state.last_error = None
            state.save(paths.state)
            say(f"archive: {archive} ({info.describe()})")

        print(f"Archive: {archive} ({describe_archive(archive)})")
        handoff = handoff_command(archive)
        if handoff:
            print(f"Handoff: {handoff}")
        else:
            print("Handoff: tools/chat_import is not on this branch; the archive is ready for it.")

    return EXIT_OK


def execute(args: argparse.Namespace, paths: Paths) -> int:
    redactor = Redactor([os.environ.get("OP_SERVICE_ACCOUNT_TOKEN") or ""])
    say = lambda message: print(redactor(str(message)), flush=True)
    mode = resolve_mode(args)
    cdp_url = resolve_cdp_url(args.cdp_url) if mode == "attach" else None

    if mode == "attach":
        if args.credentials != "seeded":
            say(
                "attach mode ignores --credentials: the session belongs to the managed Chrome, "
                "so sign in on the visible desktop and the next verify picks it up."
            )
        if not args.headed:
            say("note: --headless has no effect in attach mode; the managed Chrome stays as it is.")
    elif not args.headed:
        say(
            "warning: headless Chrome is not reliable for a Google session bound to this "
            "machine; prefer --headed."
        )

    state = (
        PipelineState.load(paths.state, profile_dir=str(paths.profile), out_dir=str(paths.out))
        if args.resume
        else PipelineState(
            profile_dir=str(paths.profile), out_dir=str(paths.out), account=args.account
        )
    )
    if args.account:
        state.account = args.account
    ctx = Context(
        args=args,
        paths=paths,
        state=state,
        say=say,
        redactor=redactor,
        mode=mode,
        cdp_url=cdp_url,
        saver=save_attached_download if mode == "attach" else save_download,
    )

    try:
        if mode == "attach":
            say(f"browser: attaching to the managed Chrome at {cdp_url} (never launched or closed here)")
            with open_attached_session(cdp_url, paths.out) as session:
                return execute_stages(session, ctx)
        with open_session(
            paths.profile,
            paths.out,
            headless=not args.headed,
            chrome_path=args.chrome_path,
        ) as session:
            return execute_stages(session, ctx)
    except BrowserError as exc:
        state.last_error = redactor(str(exc))
        try:
            state.save(paths.state)
        except OSError:
            pass
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.seeded:
        args.credentials = "seeded"
    paths = resolve_paths(args)

    try:
        if args.stage == "status":
            return print_status(args, paths)

        if args.dry_run:
            print_plan(args, paths)
            return EXIT_OK

        if args.restore_profile:
            return restore_profile(paths.profile, Path(args.backup_target).expanduser(), print, force=args.force)

        if args.backup_profile:
            return backup_profile(paths.profile, Path(args.backup_target).expanduser(), print)

        mode = resolve_mode(args)
        problems = location_problems(paths, include_profile=mode == "profile")
        if problems and not args.allow_repo_paths:
            for problem in problems:
                print(f"Refusing to run: {problem}", file=sys.stderr)
            return EXIT_CONFIG

        block = active_auth_block(paths, force=args.force) if mode == "profile" else None
        if block:
            print(
                f"Refusing to run: Google challenged this session at {block.get('at')} "
                f"({block.get('class')}); retries are blocked for {AUTH_BLOCK_TTL_HOURS}h. "
                f"Pass --force to override. Screenshot: {block.get('screenshot_path')}",
                file=sys.stderr,
            )
            return EXIT_NEEDS_HUMAN

        return execute(args, paths)
    except PipelineError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("Interrupted; rerun with --resume to continue.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
