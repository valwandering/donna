"""Create a Google Takeout export in an already-signed-in browser profile.

The UI is driven by accessible roles and labels, never by brittle CSS alone.
Every step is one attempt: when a page does not match a known shape, the page
tree and a screenshot are written under ``<out-dir>/.state/screens/`` and the
run fails with a message that names them, instead of guessing or looping.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Sequence

from .browser import capture
from .errors import UnexpectedUiError
from .ui import (
    by_role,
    by_text,
    check,
    click,
    find,
    last,
    locator_text,
    settle,
    wait_for_text,
)

TAKEOUT_URL = "https://takeout.google.com/"
DEFAULT_PRODUCTS = ("My Activity", "Gemini Apps", "Gemini")
DEFAULT_SIZE = "2 GB"
DEFAULT_FILE_TYPE = ".zip"
DEFAULT_FREQUENCY = "Export once"
DEFAULT_DELIVERY = "Send download link via email"

CONFIRM_PATTERNS = (
    "preparing your archive",
    "we'll email you",
    "export is in progress",
    "your export is being created",
    "you'll get an email",
    "google is preparing",
    "created your export",
    "archive is being created",
    "we are preparing your archive",
)

PANEL_MARKERS = (
    "All activity data included",
    "Select activity data to include",
    "Included activity data",
)

_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(GB|MB)", re.IGNORECASE)


@dataclass(frozen=True)
class Step:
    index: int
    slug: str
    summary: str


EXPORT_STEPS = (
    Step(1, "open-takeout", "Open takeout.google.com in the signed-in profile"),
    Step(2, "deselect-all", "Deselect every product so only the requested data is exported"),
    Step(
        3,
        "my-activity",
        "Select My Activity, choose 'All activity data included', clear it, then include Gemini Apps and Gemini",
    ),
    Step(4, "next-step", "Advance to the delivery settings step"),
    Step(5, "delivery", "Choose 'Send download link via email'"),
    Step(6, "frequency", "Choose 'Export once'"),
    Step(7, "file-type", "Choose the .zip archive format"),
    Step(8, "size", "Choose 2 GB, or the largest size the account offers"),
    Step(9, "create-export", "Click 'Create export'"),
    Step(10, "confirm", "Wait for the confirmation that Google will email the download link"),
)


@dataclass(frozen=True)
class ExportPlan:
    products: tuple[str, ...] = DEFAULT_PRODUCTS
    size: str | None = DEFAULT_SIZE
    file_type: str = DEFAULT_FILE_TYPE
    frequency: str = DEFAULT_FREQUENCY
    delivery: str = DEFAULT_DELIVERY

    @property
    def activity_product(self) -> str:
        return self.products[0] if self.products else "My Activity"

    @property
    def sub_products(self) -> tuple[str, ...]:
        return tuple(self.products[1:]) if len(self.products) > 1 else ("Gemini Apps", "Gemini")

    def describe(self) -> str:
        inner = " + ".join(self.sub_products)
        size = self.size or "largest available"
        return (
            f"{self.activity_product} → {inner}; {self.file_type}; {size}; "
            f"{self.frequency.lower()}; {self.delivery.lower()}"
        )


@dataclass(frozen=True)
class ExportResult:
    submitted: bool
    confirmation: str
    plan: ExportPlan
    artifacts: tuple[str, ...] = ()


def _fail(page: Any, state_dir: str, step: Step, message: str) -> None:
    shot = capture(page, state_dir, step.index, step.slug)
    where = []
    if shot.screenshot:
        where.append(f"screenshot {shot.screenshot}")
    if shot.snapshot:
        where.append(f"page dump {shot.snapshot}")
    suffix = (" Saved " + " and ".join(where) + ".") if where else ""
    raise UnexpectedUiError(message + suffix)


def _click(
    page: Any,
    candidates: Sequence[Any],
    what: str,
    state_dir: str,
    step: Step,
    *,
    timeout_ms: int = 15000,
) -> None:
    if not click(page, candidates, timeout_ms=timeout_ms):
        _fail(page, state_dir, step, f"Could not {what}.")


def _require_check(
    page: Any,
    candidates: Sequence[Any],
    what: str,
    state_dir: str,
    step: Step,
    *,
    timeout_ms: int = 15000,
) -> None:
    if not check(page, candidates, timeout_ms=timeout_ms):
        _fail(page, state_dir, step, f"Could not {what}.")


def open_takeout(page: Any, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[0]
    page.goto(TAKEOUT_URL, wait_until="domcontentloaded")
    settle(page)
    if "accounts.google.com" in (getattr(page, "url", "") or ""):
        _fail(
            page,
            state_dir,
            step,
            "Takeout redirected to the Google sign-in page; the profile session is no longer valid.",
        )
    if (
        find(
            page,
            [by_text("Deselect all"), by_role("button", name=re.compile("deselect all", re.I))],
            timeout_ms=45000,
        )
        is None
    ):
        _fail(page, state_dir, step, "The Takeout product list never loaded.")
    log("Takeout: product list is open")


def deselect_all(page: Any, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[1]
    _click(
        page,
        [
            by_role("button", name=re.compile("deselect all", re.I)),
            by_role("link", name=re.compile("deselect all", re.I)),
            by_text("Deselect all"),
        ],
        "deselect every product",
        state_dir,
        step,
        timeout_ms=20000,
    )
    log("Takeout: all products deselected")


def _panel_is_open(page: Any, timeout_ms: int = 2000) -> bool:
    return find(page, [by_text(marker) for marker in PANEL_MARKERS], timeout_ms=timeout_ms) is not None


def select_activity(page: Any, plan: ExportPlan, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[2]
    activity = plan.activity_product
    _require_check(
        page,
        [
            by_role("checkbox", name=re.compile(rf"^{re.escape(activity)}$", re.I)),
            by_text(activity, exact=True),
        ],
        f"select {activity}",
        state_dir,
        step,
    )

    if not _panel_is_open(page):
        _click(
            page,
            [
                by_role("button", name=re.compile(rf"^{re.escape(activity)}$", re.I)),
                by_text(activity, exact=True),
            ],
            f"open the {activity} panel",
            state_dir,
            step,
            timeout_ms=8000,
        )
    if not _panel_is_open(page, timeout_ms=8000):
        _fail(page, state_dir, step, f"The {activity} options panel did not open.")

    _click(
        page,
        [
            by_role("radio", name=re.compile("all activity data included", re.I)),
            by_role("button", name=re.compile("all activity data included", re.I)),
            by_text("All activity data included"),
        ],
        "choose 'All activity data included'",
        state_dir,
        step,
        timeout_ms=8000,
    )

    _click(
        page,
        [
            last(by_role("button", name=re.compile("deselect all", re.I))),
            last(by_role("link", name=re.compile("deselect all", re.I))),
            last(by_text("Deselect all")),
        ],
        "clear the activity sub-products with the panel's Deselect all",
        state_dir,
        step,
        timeout_ms=8000,
    )

    for index, product in enumerate(plan.sub_products):
        candidates = [
            by_role("checkbox", name=re.compile(rf"^{re.escape(product)}$", re.I)),
            by_text(product, exact=True),
        ]
        if index == 0:
            _require_check(
                page, candidates, f"select {product}", state_dir, step, timeout_ms=10000
            )
        else:
            check(page, candidates, timeout_ms=1500)

    _click(
        page,
        [
            last(by_role("button", name=re.compile(r"^ok$", re.I))),
            last(by_role("button", name=re.compile(r"^(ok|done|apply)$", re.I))),
            by_text("OK", exact=True),
        ],
        "confirm the activity panel with OK",
        state_dir,
        step,
        timeout_ms=8000,
    )
    log(f"Takeout: {plan.describe()} selected")


def select_top_level_extras(page: Any, plan: ExportPlan, log: Callable[[str], None]) -> None:
    """Check a standalone 'Gemini' product (Gems) when Takeout offers one."""

    for product in plan.products[1:]:
        candidates = [
            by_role("checkbox", name=re.compile(rf"^{re.escape(product)}$", re.I)),
            by_text(product, exact=True),
        ]
        if find(page, candidates, timeout_ms=1200) is None:
            continue
        if check(page, candidates, timeout_ms=3000):
            log(f"Takeout: also selected the standalone {product} product")


def go_to_next_step(page: Any, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[3]
    _click(
        page,
        [
            by_role("button", name=re.compile("next step", re.I)),
            by_role("link", name=re.compile("next step", re.I)),
            by_text("Next step"),
        ],
        "advance to delivery settings with 'Next step'",
        state_dir,
        step,
        timeout_ms=30000,
    )
    settle(page)
    log("Takeout: delivery settings step")


def choose_delivery(page: Any, plan: ExportPlan, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[4]
    _click(
        page,
        [
            by_role("radio", name=re.compile(r"send download link via email", re.I)),
            by_role("button", name=re.compile(r"send download link via email", re.I)),
            by_text(plan.delivery),
        ],
        "choose 'Send download link via email'",
        state_dir,
        step,
        timeout_ms=20000,
    )
    log("Takeout: delivery by email")


def choose_frequency(page: Any, plan: ExportPlan, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[5]
    _click(
        page,
        [
            by_role("radio", name=re.compile(r"^export once$", re.I)),
            by_role("button", name=re.compile(r"^export once$", re.I)),
            by_text(plan.frequency),
        ],
        "choose 'Export once'",
        state_dir,
        step,
        timeout_ms=15000,
    )
    log("Takeout: export once")


def choose_file_type(page: Any, plan: ExportPlan, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[6]
    if not click(
        page,
        [
            by_role("radio", name=re.compile(r"\.zip", re.I)),
            by_role("button", name=re.compile(r"\.zip", re.I)),
            by_text(plan.file_type, exact=True),
        ],
        timeout_ms=8000,
    ):
        if find(page, [by_text(".tgz", exact=True)], timeout_ms=1500) is not None:
            _fail(page, state_dir, step, "The page offers .tgz but not .zip; refusing to guess.")
        log("Takeout: file type already defaults to .zip")
    else:
        log("Takeout: .zip selected")


def _size_options(page: Any) -> list[tuple[int, str, Any]]:
    options: list[tuple[int, str, Any]] = []
    try:
        radios = page.get_by_role("radio")
        count = min(int(radios.count()), 40)
    except Exception:
        return options
    for index in range(count):
        try:
            locator = radios.nth(index)
            label = locator_text(locator)
        except Exception:
            continue
        match = _SIZE_RE.search(label)
        if not match:
            continue
        amount = float(match.group(1))
        unit = match.group(2).upper()
        size = int(amount * (1024**3 if unit == "GB" else 1024**2))
        options.append((size, label.strip() or match.group(0), locator))
    return options


def _preferred_bytes(size: str | None) -> int | None:
    if not size:
        return None
    match = _SIZE_RE.search(size)
    if not match:
        return None
    amount = float(match.group(1))
    return int(amount * (1024**3 if match.group(2).upper() == "GB" else 1024**2))


def choose_size(page: Any, plan: ExportPlan, state_dir: str, log: Callable[[str], None]) -> None:
    step = EXPORT_STEPS[7]
    options = _size_options(page)
    if not options:
        log("Takeout: no size options on this account; keeping the default")
        return
    preferred = _preferred_bytes(plan.size)
    chosen = None
    if preferred is not None:
        chosen = next((item for item in options if item[0] == preferred), None)
    if chosen is None:
        chosen = max(options, key=lambda item: item[0])
    try:
        chosen[2].click(timeout=8000)
    except Exception:
        if not click(page, [by_text(chosen[1], exact=True)], timeout_ms=5000):
            _fail(page, state_dir, step, f"Could not select the export size {chosen[1]!r}.")
    log(f"Takeout: size {chosen[1]}")


def submit_export(page: Any, state_dir: str, log: Callable[[str], None]) -> str:
    step = EXPORT_STEPS[8]
    _click(
        page,
        [
            by_role("button", name=re.compile(r"^create export$", re.I)),
            by_text("Create export"),
        ],
        "click 'Create export'",
        state_dir,
        step,
        timeout_ms=30000,
    )
    settle(page)
    confirmation = wait_for_text(page, CONFIRM_PATTERNS, timeout_ms=90000)
    if confirmation is None:
        if click(
            page,
            [
                by_role("button", name=re.compile(r"^create export$", re.I)),
                by_text("Create export"),
            ],
            timeout_ms=2500,
        ):
            settle(page)
            confirmation = wait_for_text(page, CONFIRM_PATTERNS, timeout_ms=60000)
    if confirmation is None:
        _fail(
            page,
            state_dir,
            EXPORT_STEPS[9],
            "The export request was clicked but no confirmation appeared; refusing to assume it was created.",
        )
    log(f"Takeout: export requested ({confirmation})")
    return confirmation


def create_export(
    page: Any,
    plan: ExportPlan,
    state_dir: str,
    *,
    log: Callable[[str], None] = lambda _message: None,
) -> ExportResult:
    open_takeout(page, state_dir, log)
    deselect_all(page, state_dir, log)
    select_activity(page, plan, state_dir, log)
    select_top_level_extras(page, plan, log)
    go_to_next_step(page, state_dir, log)
    choose_delivery(page, plan, state_dir, log)
    choose_frequency(page, plan, state_dir, log)
    choose_file_type(page, plan, state_dir, log)
    choose_size(page, plan, state_dir, log)
    confirmation = submit_export(page, state_dir, log)
    return ExportResult(submitted=True, confirmation=confirmation, plan=plan)
