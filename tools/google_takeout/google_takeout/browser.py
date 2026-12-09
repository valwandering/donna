"""Chromium launch on a persistent profile, page captures, and profile facts.

The profile directory is the durable state of this pipeline: it carries the
Google session between runs and across machine sleeps. It therefore lives under
``~/.capy/work/google-profile`` unless the operator says otherwise, and it is
never written inside the repository.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Iterator

from .errors import BrowserError
from .ui import visible_text

DEFAULT_PROFILE_DIR = Path.home() / ".capy" / "work" / "google-profile"
DEFAULT_OUT_DIR = Path.home() / ".capy" / "work" / "takeout"

SYSTEM_CHROME_CANDIDATES = (
    "/usr/local/bin/google-chrome",
    "/usr/bin/google-chrome",
    "/usr/local/bin/chromium",
    "/usr/bin/chromium",
)

# Volatile caches inflate a profile by gigabytes and change on every launch.
FINGERPRINT_SKIP_DIRS = {
    "Cache",
    "Code Cache",
    "Crashpad",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "GPUCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "Media Cache",
    "ShaderCache",
    "Service Worker",
}


@dataclass
class Session:
    context: Any
    page: Any
    profile_dir: Path
    out_dir: Path
    download_dir: Path
    mode: str = "profile"

    @property
    def state_dir(self) -> Path:
        return self.out_dir / ".state"

    def new_tab(self, label: str = "stage") -> Any:
        """A tab for one stage; the whole context is ours and closes with it."""

        return self.context.new_page()

    def close(self) -> None:
        try:
            self.context.close()
        except Exception:
            pass


@dataclass(frozen=True)
class Capture:
    screenshot: Path | None
    snapshot: Path | None


def resolve_chrome(browser_type: Any = None, explicit: str | Path | None = None) -> str:
    """Require the real Chrome binary; Playwright's bundled Chromium is not used.

    Google binds signed-in sessions to the machine's hardware key. The profile is
    seeded by hand in desktop Chrome under Xvfb, so automation must drive the
    same real Chrome build rather than a different Chromium.
    """

    if explicit:
        path = Path(explicit).expanduser()
        if not path.exists():
            raise BrowserError(f"Chrome binary not found at {path}.")
        return str(path)

    env_path = os.environ.get("DONNA_CHROME_PATH")
    if env_path:
        path = Path(env_path).expanduser()
        if path.exists():
            return str(path)

    for candidate in SYSTEM_CHROME_CANDIDATES:
        if Path(candidate).exists():
            return candidate

    raise BrowserError(
        "Google Chrome is not installed; this pipeline drives real google-chrome "
        "(see tools/google_takeout/bootstrap.sh)."
    )


@contextmanager
def open_session(
    profile_dir: str | Path = DEFAULT_PROFILE_DIR,
    out_dir: str | Path = DEFAULT_OUT_DIR,
    *,
    headless: bool = False,
    chrome_path: str | Path | None = None,
    default_timeout_ms: int = 30000,
) -> Iterator[Session]:
    """Open the persistent profile. Headed is the default; the seeded session is the point."""

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise BrowserError(
            "Playwright is not installed; run tools/google_takeout/bootstrap.sh."
        ) from exc

    profile = Path(profile_dir).expanduser()
    out = Path(out_dir).expanduser()
    download_dir = out / "downloads"
    try:
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        download_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise BrowserError(f"Could not create the profile or output directory: {exc}") from exc

    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile),
        "headless": headless,
        "accept_downloads": True,
        "downloads_path": str(download_dir),
        "locale": "en-US",
        "timezone_id": "America/Los_Angeles",
        "viewport": {"width": 1440, "height": 900},
        "args": [
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
        ],
    }

    try:
        with sync_playwright() as playwright:
            executable = resolve_chrome(playwright.chromium, chrome_path)
            if executable:
                kwargs["executable_path"] = executable
            try:
                context = playwright.chromium.launch_persistent_context(**kwargs)
            except Exception as exc:
                message = str(exc)
                if "SingletonLock" in message or "profile" in message.lower() and "in use" in message.lower():
                    raise BrowserError(
                        f"The Chrome profile at {profile} is in use; close every Chrome window using it and retry."
                    ) from exc
                raise BrowserError(f"Chromium could not start: {message.splitlines()[0][:300]}") from exc

            context.set_default_timeout(default_timeout_ms)
            page = context.pages[0] if context.pages else context.new_page()
            session = Session(
                context=context,
                page=page,
                profile_dir=profile,
                out_dir=out,
                download_dir=download_dir,
            )
            try:
                yield session
            finally:
                session.close()
    except BrowserError:
        raise
    except Exception as exc:  # pragma: no cover - driver-level failure
        raise BrowserError(f"Chromium session failed: {type(exc).__name__}") from exc


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "page"


def sanitize_url(url: str) -> str:
    """Keep scheme, host and path so dumps never carry auth tokens or emails in queries."""

    if not url:
        return ""
    without_fragment = url.split("#", 1)[0]
    return without_fragment.split("?", 1)[0]


def describe_page(page: Any) -> str:
    lines = [f"url: {sanitize_url(getattr(page, 'url', '') or '')}"]
    try:
        snapshot = page.accessibility.snapshot()
    except Exception:
        snapshot = None
    if snapshot is not None:
        lines.append("accessibility tree:")
        lines.append(json.dumps(snapshot, indent=2)[:40000])
    else:
        lines.append("accessibility tree: unavailable")
    try:
        text = visible_text(page)
    except Exception:
        text = ""
    if text:
        lines.append("visible text:")
        lines.append(text[:12000])
    return "\n".join(lines) + "\n"


def capture(page: Any, state_dir: str | Path, step: int, slug: str) -> Capture:
    """Write a screenshot and a page dump; names only ever carry our own step slug."""

    screens = Path(state_dir).expanduser() / "screens"
    try:
        screens.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return Capture(None, None)

    stem = f"step-{max(1, int(step)):02d}-{slugify(slug)}"
    snapshot_path = screens / f"{stem}.txt"
    screenshot_path = screens / f"{stem}.png"

    try:
        snapshot_path.write_text(describe_page(page), encoding="utf-8")
    except Exception:
        snapshot_path = None

    try:
        page.screenshot(path=str(screenshot_path), full_page=True)
    except Exception:
        screenshot_path = None

    return Capture(screenshot_path, snapshot_path)


def manual_login_command(profile_dir: str | Path = DEFAULT_PROFILE_DIR) -> str:
    profile = Path(profile_dir).expanduser()
    return (
        f'google-chrome --user-data-dir="{profile}" --no-first-run '
        f"--no-default-browser-check https://accounts.google.com"
    )


def human_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size} B"


def profile_fingerprint(profile_dir: str | Path) -> dict[str, Any]:
    """Cheap, cache-excluding facts that prove the profile survived to a later run."""

    path = Path(profile_dir).expanduser()
    if not path.exists():
        return {"exists": False, "files": 0, "bytes": 0, "mtime": None, "root_mtime": None}

    files = 0
    total = 0
    newest = 0.0
    for root, dirs, names in os.walk(path):
        dirs[:] = [name for name in dirs if name not in FINGERPRINT_SKIP_DIRS]
        for name in names:
            try:
                stat = os.stat(os.path.join(root, name))
            except OSError:
                continue
            files += 1
            total += stat.st_size
            newest = max(newest, stat.st_mtime)
            if files >= 200000:
                break
        if files >= 200000:
            break

    try:
        root_mtime = path.stat().st_mtime
    except OSError:
        root_mtime = 0.0

    def stamp(value: float) -> str | None:
        if not value:
            return None
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(timespec="seconds")

    return {
        "exists": True,
        "files": files,
        "bytes": total,
        "mtime": stamp(newest),
        "root_mtime": stamp(root_mtime),
    }
