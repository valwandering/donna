"""Synthetic-fixture tests for the Google Takeout chat importer.

Every fixture here is invented text written into ``tmp_path``; no real chat data
is ever read, stored, or committed.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import tarfile
import zipfile

import pytest

from chat_import import search, store, takeout

GEMINI_PRODUCT = "Takeout/My Activity/Gemini Apps/MyActivity.json"
BARD_PRODUCT = "Takeout/My Activity/Bard/MyActivity.json"
AI_STUDIO_PRODUCT = "Takeout/My Activity/AI Studio/MyActivity.json"
SEARCH_NOISE = "Takeout/My Activity/Search/MyActivity.json"
CHROME_NOISE = "Takeout/My Activity/Chrome/MyActivity.json"


# ------------------------------------------------------------------ fixtures


def variant_a_event(
    request: str,
    response: str,
    *,
    time: str = "2026-11-02T18:04:18.123Z",
    title: str = "Synthetic chat",
    url: str = "https://gemini.google.com/app/c/conv-alpha",
) -> dict:
    return {
        "header": "Gemini Apps",
        "title": title,
        "titleUrl": url,
        "time": time,
        "products": ["Gemini Apps"],
        "details": [
            {"name": "Request", "value": request},
            {"name": "Response", "value": response},
        ],
    }


def variant_b_event(
    request_blob: str,
    response_blob: str,
    *,
    time: str = "2026-10-05T12:00:00Z",
) -> dict:
    return {
        "header": "Gemini Apps",
        "time": time,
        "userInteractions": [
            {
                "userInteraction": {
                    "endpoint": 2,
                    "request": request_blob,
                    "response": response_blob,
                }
            }
        ],
    }


def protobuf_request(text: str) -> str:
    return json.dumps([None, None, None, text, None, [None, None, None, "en"]])


def protobuf_response(text: str) -> str:
    return json.dumps({"candidates": [{"text": text}], "model": "gemini-1.5-pro-002"})


HTML_ACTIVITY = """<!doctype html>
<html><head><title>My Activity</title></head><body>
<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp">
  <div class="header-cell mdl-cell mdl-cell--12-col">
    <p class="mdl-typography--title">Gemini Apps</p>
  </div>
  <div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">
    How do I turn off the water main?<br>
    <a href="https://gemini.google.com/app/c/html-conv">Gemini Apps</a><br>
    Nov 2, 2026, 10:04:18 AM PST<br>
  </div>
</div>
<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp">
  <div class="header-cell mdl-cell mdl-cell--12-col">
    <p class="mdl-typography--title">Gemini Apps</p>
  </div>
  <div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">
    Where is the meter?<br>
    <a href="https://gemini.google.com/app/c/html-conv">Gemini Apps</a><br>
    Nov 3, 2026, 8:30:00 AM PST<br>
  </div>
</div>
</body></html>
"""


def write_zip(path: Path, files: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, payload in files.items():
            data = payload.encode("utf-8") if isinstance(payload, str) else payload
            archive.writestr(name, data)
    return path


def write_tgz(path: Path, files: dict[str, str | bytes]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in files.items():
            data = payload.encode("utf-8") if isinstance(payload, str) else payload
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def write_dir(root: Path, files: dict[str, str | bytes]) -> Path:
    for name, payload in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload.encode("utf-8") if isinstance(payload, str) else payload)
    return root


@pytest.fixture()
def alpha_archive(tmp_path: Path) -> Path:
    events = [
        variant_a_event(
            "How do I turn off the water main?",
            "Find the shutoff valve next to the meter and turn it clockwise.",
            time="2026-11-02T18:04:18.123Z",
        ),
        variant_a_event(
            "Where is the meter exactly?",
            "In the basement behind the furnace.",
            time="2026-11-02T18:06:00Z",
        ),
        variant_a_event(
            "When does the lease end?",
            "June 30, 2027.",
            time="2026-12-01T10:00:00Z",
            title="Lease date",
            url="https://gemini.google.com/app/c/conv-beta",
        ),
    ]
    return write_zip(tmp_path / "takeout.zip", {GEMINI_PRODUCT: json.dumps(events)})


def read_md(path: Path) -> tuple[dict[str, str], list[store.Message]]:
    return store.parse_conversation_md(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------- parsing


def test_variant_a_import_writes_conversations_index_and_readme(tmp_path: Path, alpha_archive: Path) -> None:
    out = tmp_path / "memory"
    summary = takeout.import_takeout(alpha_archive, out)

    assert summary.new_conversations == 2
    assert summary.new_turns == 3
    assert summary.written_conversations == 2

    alpha = out / "chats/gemini/2026-11/conv-alpha.md"
    beta = out / "chats/gemini/2026-12/conv-beta.md"
    assert alpha.is_file() and beta.is_file()

    meta, messages = read_md(alpha)
    assert meta["source"] == "gemini"
    assert meta["conversation_id"] == "conv-alpha"
    assert meta["title"] == "Synthetic chat"
    assert meta["url"] == "https://gemini.google.com/app/c/conv-alpha"
    assert meta["started_at"] == "2026-11-02T18:04:18Z"
    assert meta["ended_at"] == "2026-11-02T18:06:00Z"
    assert meta["turn_count"] == "2"
    assert [message.role for message in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[0].text == "How do I turn off the water main?"
    assert messages[1].text.startswith("Find the shutoff valve")
    assert all(message.decoded == "full" for message in messages)

    rows = store.read_index(out)
    assert [row["conversation_id"] for row in rows] == ["conv-alpha", "conv-beta"]
    assert rows[0]["path"] == "chats/gemini/2026-11/conv-alpha.md"
    assert rows[0]["first_prompt"] == "How do I turn off the water main?"
    assert rows[0]["turn_count"] == 2
    assert rows[1]["first_prompt"] == "When does the lease end?"

    assert (out / "README.md").is_file()
    assert store.README_MARKER in (out / "README.md").read_text(encoding="utf-8")
    assert (out / ".state/chat_import_index.json").is_file()


def test_variant_b_protobuf_json_decodes_both_sides(tmp_path: Path) -> None:
    events = [
        variant_b_event(
            protobuf_request("How do I reset the solar inverter?"),
            protobuf_response("Hold the reset button for ten seconds until the LED blinks green."),
        )
    ]
    archive = write_zip(tmp_path / "b.zip", {GEMINI_PRODUCT: json.dumps(events)})
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.new_turns == 1
    path = next(out.glob("chats/gemini/*/*.md"))
    meta, messages = read_md(path)
    assert meta["turn_count"] == "1"
    assert messages[0].role == "user"
    assert messages[0].text == "How do I reset the solar inverter?"
    assert messages[0].decoded == "full"
    assert messages[1].text == "Hold the reset button for ten seconds until the LED blinks green."


def test_undecodable_blob_is_partial_and_annotated(tmp_path: Path) -> None:
    events = [variant_b_event("{not valid json", protobuf_response("Use the app to check production."))]
    archive = write_zip(tmp_path / "partial.zip", {GEMINI_PRODUCT: json.dumps(events)})
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.new_turns == 1
    path = next(out.glob("chats/gemini/*/*.md"))
    meta, messages = read_md(path)
    assert messages[-1].text == "Use the app to check production."
    assert messages[-1].decoded == "partial"
    text = path.read_text(encoding="utf-8")
    assert "> [!note]" in text
    assert "`decoded: partial`" in text


def test_html_fallback_import(tmp_path: Path) -> None:
    archive = write_zip(
        tmp_path / "html.zip",
        {"Takeout/My Activity/Gemini Apps/MyActivity.html": HTML_ACTIVITY},
    )
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.new_turns == 2
    path = next(out.glob("chats/gemini/*/html-conv.md"))
    meta, messages = read_md(path)
    assert meta["conversation_id"] == "html-conv"
    assert meta["started_at"] == "2026-11-02T18:04:18Z"
    assert meta["ended_at"] == "2026-11-03T16:30:00Z"
    assert meta["turn_count"] == "2"
    assert messages[0].text == "How do I turn off the water main?"
    assert messages[0].decoded == "html"
    body = path.read_text(encoding="utf-8")
    assert "`decoded: html`" in body
    assert "Where is the meter?" in body


def test_multi_product_archive_ignores_other_products(tmp_path: Path) -> None:
    events = [variant_a_event("Is the water heater gas or electric?", "It is gas.")]
    bard = [variant_a_event("Draft a note to the plumber", "Dear plumber, ...")]
    studio = [{"title": "Prompt", "time": "2026-09-01T00:00:00Z", "details": [{"name": "Request", "value": "AI studio prompt"}, {"name": "Response", "value": "AI studio answer"}]}]
    archive = write_zip(
        tmp_path / "mixed.zip",
        {
            GEMINI_PRODUCT: json.dumps(events),
            BARD_PRODUCT: json.dumps(bard),
            AI_STUDIO_PRODUCT: json.dumps(studio),
            SEARCH_NOISE: json.dumps([{"title": "searched for rental law", "time": "2026-01-01T00:00:00Z"}]),
            CHROME_NOISE: json.dumps([{"title": "visited zillow", "time": "2026-01-01T00:00:00Z"}]),
        },
    )
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.new_conversations == 3
    sources = {path.parent.parent.name for path in out.glob("chats/*/*/*.md")}
    assert sources == {"gemini", "bard", "ai-studio"}
    assert not (out / "chats/search").exists()
    assert not (out / "chats/chrome").exists()
    assert "searched for rental law" not in "".join(
        path.read_text(encoding="utf-8") for path in out.glob("chats/*/*/*.md")
    )


def test_grouping_by_title_url(tmp_path: Path) -> None:
    events = [
        variant_a_event("First prompt", "First answer", time="2026-11-02T18:00:00Z"),
        variant_a_event("Second prompt", "Second answer", time="2026-11-02T18:05:00Z"),
        variant_a_event(
            "Other conversation",
            "Other answer",
            time="2026-11-03T09:00:00Z",
            url="https://gemini.google.com/app/c/conv-other",
        ),
    ]
    archive = write_zip(tmp_path / "group.zip", {GEMINI_PRODUCT: json.dumps(events)})
    out = tmp_path / "memory"
    takeout.import_takeout(archive, out)

    grouped = out / "chats/gemini/2026-11/conv-alpha.md"
    other = out / "chats/gemini/2026-11/conv-other.md"
    assert grouped.is_file() and other.is_file()
    meta, messages = read_md(grouped)
    assert meta["turn_count"] == "2"
    assert [message.text for message in messages if message.role == "user"] == ["First prompt", "Second prompt"]


def test_grouping_falls_back_to_request_hash(tmp_path: Path) -> None:
    events = [
        variant_a_event("What is the trash pickup day?", "Tuesday.", time="2026-11-02T18:00:00Z", url=""),
        variant_a_event("What is the trash pickup day?", "Tuesday morning.", time="2026-11-02T18:01:00Z", url=""),
        variant_a_event("What is the water bill amount?", "$84.", time="2026-11-02T18:02:00Z", url=""),
    ]
    archive = write_zip(tmp_path / "fallback.zip", {GEMINI_PRODUCT: json.dumps(events)})
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.new_conversations == 2
    paths = sorted(out.glob("chats/gemini/2026-11/local-*.md"))
    assert len(paths) == 2
    assert all(path.stem.startswith("local-") for path in paths)


def test_streaming_json_reader_handles_tiny_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(takeout, "CHUNK_SIZE", 5)
    events = [
        variant_a_event("Streaming prompt one", "Streaming answer one", time="2026-11-02T18:00:00Z"),
        variant_a_event("Streaming prompt two", "Streaming answer two", time="2026-11-02T18:01:00Z"),
    ]
    archive = write_zip(tmp_path / "stream.zip", {GEMINI_PRODUCT: json.dumps(events, indent=2)})
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.new_turns == 2
    assert summary.scanned.events_seen == 2


# ----------------------------------------------------------------- dedupe


def test_reimport_is_idempotent(tmp_path: Path, alpha_archive: Path) -> None:
    out = tmp_path / "memory"
    first = takeout.import_takeout(alpha_archive, out)
    assert first.new_turns == 3

    snapshot = {path: path.read_text(encoding="utf-8") for path in out.rglob("*.md")}
    cursor_before = (out / ".state/chat_import_index.json").read_text(encoding="utf-8")

    second = takeout.import_takeout(alpha_archive, out)
    assert second.new_turns == 0
    assert second.new_conversations == 0
    assert second.already_imported == 3
    assert second.written_conversations == 0
    assert {path: path.read_text(encoding="utf-8") for path in out.rglob("*.md")} == snapshot
    assert (out / ".state/chat_import_index.json").read_text(encoding="utf-8") == cursor_before


def test_incremental_import_adds_only_new_turns(tmp_path: Path, alpha_archive: Path) -> None:
    out = tmp_path / "memory"
    takeout.import_takeout(alpha_archive, out)

    newer_events = [
        variant_a_event(
            "How do I turn off the water main?",
            "Find the shutoff valve next to the meter and turn it clockwise.",
            time="2026-11-02T18:04:18.123Z",
        ),
        variant_a_event(
            "The valve is stuck, what now?",
            "Call the water district before forcing it.",
            time="2026-12-15T09:00:00Z",
        ),
        variant_a_event(
            "When is rent due?",
            "The first of each month, with a grace period through the fifth.",
            time="2027-01-04T15:30:00Z",
            title="Rent schedule",
            url="https://gemini.google.com/app/c/conv-gamma",
        ),
    ]
    newer = write_zip(tmp_path / "newer.zip", {GEMINI_PRODUCT: json.dumps(newer_events)})
    summary = takeout.import_takeout(newer, out)

    assert summary.new_conversations == 1
    assert summary.new_turns == 2
    assert summary.already_imported == 1

    meta, messages = read_md(out / "chats/gemini/2026-11/conv-alpha.md")
    assert meta["turn_count"] == "3"
    assert meta["ended_at"] == "2026-12-15T09:00:00Z"
    users = [message.text for message in messages if message.role == "user"]
    assert users == [
        "How do I turn off the water main?",
        "Where is the meter exactly?",
        "The valve is stuck, what now?",
    ]
    assert (out / "chats/gemini/2027-01/conv-gamma.md").is_file()

    rows = store.read_index(out)
    assert [row["conversation_id"] for row in rows] == ["conv-alpha", "conv-beta", "conv-gamma"]
    assert {row["conversation_id"]: row["turn_count"] for row in rows}["conv-alpha"] == 3


def test_dry_run_reports_and_writes_nothing(tmp_path: Path, alpha_archive: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "memory"
    code = takeout.main(["--zip", str(alpha_archive), "--out", str(out), "--dry-run"])

    assert code == 0
    assert not out.exists()
    printed = capsys.readouterr().out
    assert "new conversations: 2" in printed
    assert "new turns: 3" in printed
    assert "dry-run: nothing written" in printed


def test_dry_run_after_import_reports_zero_new(tmp_path: Path, alpha_archive: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "memory"
    takeout.import_takeout(alpha_archive, out)
    code = takeout.main(["--zip", str(alpha_archive), "--out", str(out), "--dry-run"])

    assert code == 0
    printed = capsys.readouterr().out
    assert "new conversations: 0" in printed
    assert "new turns: 0" in printed


def test_limit_caps_events(tmp_path: Path, alpha_archive: Path) -> None:
    out = tmp_path / "memory"
    summary = takeout.import_takeout(alpha_archive, out, limit=1)

    assert summary.scanned.events_seen == 1
    assert summary.new_turns == 1
    assert summary.new_conversations == 1


# ------------------------------------------------------------- archive kinds


def test_conversation_round_trip_preserves_blockquote_prompts() -> None:
    conversation = store.Conversation(
        source="gemini",
        conversation_id="round-trip",
        title="Quoted prompt",
        url="",
        messages=[
            store.Message(role="user", time="2026-01-01T00:00:00Z", text="> quoted clause from the lease", decoded="partial"),
            store.Message(role="assistant", time="2026-01-01T00:00:00Z", text="Noted.", decoded="full"),
        ],
    )
    rendered = store.render_conversation(conversation, "2026-12-09T00:00:00Z")
    meta, messages = store.parse_conversation_md(rendered)

    assert meta["turn_count"] == "1"
    assert messages[0].text == "> quoted clause from the lease"
    assert messages[0].decoded == "partial"
    assert messages[1].text == "Noted."
    assert messages[1].decoded == "full"


def test_tgz_archive_and_extracted_directory(tmp_path: Path) -> None:
    events = [variant_a_event("Tar archive prompt", "Tar archive answer")]
    tgz = write_tgz(tmp_path / "takeout.tgz", {GEMINI_PRODUCT: json.dumps(events)})
    out_tgz = tmp_path / "memory-tgz"
    assert takeout.import_takeout(tgz, out_tgz).new_turns == 1

    extracted = write_dir(
        tmp_path / "Takeout",
        {"My Activity/Gemini Apps/MyActivity.json": json.dumps(events)},
    )
    out_dir = tmp_path / "memory-dir"
    assert takeout.import_takeout(extracted, out_dir).new_turns == 1
    assert next(out_dir.glob("chats/gemini/*/*.md")).read_text(encoding="utf-8").count("### User") == 1


def test_malformed_activity_json_is_counted_not_crashed(tmp_path: Path) -> None:
    archive = write_zip(tmp_path / "broken.zip", {GEMINI_PRODUCT: '{"activities": [1, 2'})
    out = tmp_path / "memory"
    summary = takeout.import_takeout(archive, out)

    assert summary.scanned.unparsed_files == 1
    assert summary.new_turns == 0
    assert summary.new_conversations == 0


def test_missing_archive_is_a_clean_error(tmp_path: Path) -> None:
    code = takeout.main(["--zip", str(tmp_path / "nope.zip"), "--out", str(tmp_path / "memory")])
    assert code == 2
    assert not (tmp_path / "memory").exists()


# -------------------------------------------------------------------- search


def test_search_returns_ranked_hits_without_frontmatter_noise(tmp_path: Path, alpha_archive: Path) -> None:
    out = tmp_path / "memory"
    takeout.import_takeout(alpha_archive, out)

    hits = search.search(out, "water main")
    assert hits
    assert hits[0]["path"] == "chats/gemini/2026-11/conv-alpha.md"
    assert "water main" in hits[0]["snippet"].lower()
    assert "source: gemini" not in hits[0]["snippet"]

    multi = search.search(out, "lease June")
    assert multi and multi[0]["conversation_id"] == "conv-beta"
    assert len(multi[0]["matched_terms"]) == 2


def test_search_cli_prints_hits(tmp_path: Path, alpha_archive: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "memory"
    takeout.import_takeout(alpha_archive, out)

    code = search.main(["--query", "shutoff valve", "--out", str(out), "--limit", "5"])
    assert code == 0
    printed = capsys.readouterr().out
    assert "hit(s)" in printed
    assert "conv-alpha.md" in printed

    code = search.main(["--query", "nothingmatchesthis", "--out", str(out)])
    assert code == 0
    assert "no matches" in capsys.readouterr().out.lower()
