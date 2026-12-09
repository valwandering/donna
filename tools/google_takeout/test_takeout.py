"""The Takeout export sequence against a synthetic product list and settings page."""

from __future__ import annotations

from pathlib import Path

import pytest

from google_takeout.errors import UnexpectedUiError
from google_takeout.takeout import ExportPlan, create_export
from fakes import FakePage, Node, show


def build_takeout_page(*, include_activity: bool = True) -> FakePage:
    page = FakePage(url="about:blank")

    def after_ok(current: FakePage) -> None:
        show(
            current,
            [
                Node(role="checkbox", name="My Activity", checked=True),
                Node(role="button", name="My Activity"),
                Node(role="checkbox", name="Gemini"),
                Node(role="button", name="Next step", action=delivery_step),
            ],
        )

    def panel(current: FakePage) -> None:
        show(
            current,
            [
                Node(role="radio", name="All activity data included"),
                Node(role="button", name="Deselect all"),
                Node(role="checkbox", name="Gemini Apps"),
                Node(role="checkbox", name="Gemini"),
                Node(role="button", name="OK", action=after_ok),
            ],
        )

    def listing(current: FakePage) -> None:
        nodes = [Node(role="button", name="Deselect all")]
        if include_activity:
            nodes.extend(
                [
                    Node(role="checkbox", name="My Activity"),
                    Node(role="button", name="My Activity", action=panel),
                ]
            )
        show(current, nodes, url="https://takeout.google.com/")

    def delivery_step(current: FakePage) -> None:
        show(
            current,
            [
                Node(role="radio", name="Send download link via email"),
                Node(role="radio", name="Export once"),
                Node(role="radio", name=".zip"),
                Node(role="radio", name="2 GB"),
                Node(role="radio", name="50 GB"),
                Node(role="button", name="Create export", action=confirm_step),
            ],
            url="https://takeout.google.com/settings/takeout/options",
        )

    def confirm_step(current: FakePage) -> None:
        show(
            current,
            [],
            url="https://takeout.google.com/settings/takeout/downloads",
            text="Your export is being created. We'll email you when it's ready.",
        )

    page.on_goto("takeout.google.com", listing)
    return page


def test_create_export_walks_every_requested_step(tmp_path: Path):
    page = build_takeout_page()
    plan = ExportPlan()
    result = create_export(page, plan, str(tmp_path))

    assert result.submitted
    assert result.confirmation.casefold() in {"we'll email you", "your export is being created"}

    clicks = page.clicks
    assert clicks[0] == "Deselect all"
    assert clicks.index("check:My Activity") < clicks.index("All activity data included")
    assert clicks.index("All activity data included") < clicks.index("check:Gemini Apps")
    assert clicks.index("check:Gemini Apps") < clicks.index("OK")
    assert clicks.index("OK") < clicks.index("Next step")
    assert clicks.index("Next step") < clicks.index("Send download link via email")
    assert clicks.index("Send download link via email") < clicks.index("Export once")
    assert clicks.index("Export once") < clicks.index(".zip")
    assert clicks.index(".zip") < clicks.index("2 GB")
    assert clicks.index("2 GB") < clicks.index("Create export")
    assert "50 GB" not in clicks, "the preferred 2 GB size wins over the largest"

    gemini_checks = [entry for entry in clicks if entry == "check:Gemini"]
    assert gemini_checks, "the standalone Gemini product (Gems) is checked when present"


def test_create_export_prefers_the_largest_size_when_no_size_is_asked_for(tmp_path: Path):
    page = build_takeout_page()
    plan = ExportPlan(size=None)
    create_export(page, plan, str(tmp_path))
    assert "50 GB" in page.clicks
    assert "2 GB" not in page.clicks


def test_unexpected_product_list_dumps_a_screenshot_and_a_page_tree(tmp_path: Path):
    page = build_takeout_page(include_activity=False)
    with pytest.raises(UnexpectedUiError) as error:
        create_export(page, ExportPlan(), str(tmp_path))

    message = str(error.value)
    screenshot = tmp_path / "screens" / "step-03-my-activity.png"
    dump = tmp_path / "screens" / "step-03-my-activity.txt"
    assert screenshot.exists()
    assert dump.exists()
    assert "step-03-my-activity.png" in message
    assert "Could not select My Activity" in message


def test_plan_description_names_products_and_options():
    text = ExportPlan().describe()
    assert "My Activity" in text
    assert "Gemini Apps" in text
    assert ".zip" in text
    assert "2 GB" in text
