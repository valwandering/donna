"""Google Takeout chat-activity importer for Donna's durable memory store.

Reads ``Takeout/My Activity/<Gemini Apps|Bard|AI Studio>/MyActivity.json`` (or
the ``.html`` activity fallback) from a ``.zip``, a ``.tgz``/``.tar.gz``, or an
already-extracted Takeout directory, normalizes every turn, deduplicates against
``<out>/.state/chat_import_index.json``, and writes one Markdown transcript per
conversation under ``<out>/chats/<source>/<YYYY-MM>/``.

Archives are opened read-only and streamed entry by entry; the JSON activity
stream is decoded element by element so a multi-gigabyte export never needs to
fit in memory.

Event shapes handled (https://portable-ai-memory.org/providers/google/):

* Variant A - ``{"header","title","titleUrl","time","products","details":
  [{"name":"Request","value":...},{"name":"Response","value":...}]}``
* Variant B - ``{"time",...,"userInteractions":[{"userInteraction":
  {"endpoint":2,"request":"<json>","response":"<json>"}}]}`` where the request and
  response are protobuf-JSON blobs decoded best-effort.
* HTML fallback - ``MyActivity.html`` parsed with :mod:`html.parser`.
"""

from __future__ import annotations

import argparse
import codecs
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile
from typing import Any, BinaryIO, Iterable, Iterator
import zipfile

from . import store

CHUNK_SIZE = 1 << 20

PRODUCT_SOURCES = {
    "gemini apps": "gemini",
    "gemini": "gemini",
    "bard": "bard",
    "ai studio": "ai-studio",
    "aistudio": "ai-studio",
}

ACTIVITY_MEMBER_RE = re.compile(r"(?:^|/)(?P<product>[^/]+)/MyActivity\.(?P<kind>json|html)$", re.IGNORECASE)
CONVERSATION_URL_RE = re.compile(
    r"(?:gemini\.google\.com/app|bard\.google\.com/chat)/(?:c/)?([A-Za-z0-9_\-]+)"
)

PRODUCT_LABELS = {"gemini apps", "gemini", "bard", "ai studio", "aistudio"}

PREFERRED_TEXT_KEYS = frozenset(
    {
        "text",
        "content",
        "value",
        "prompt",
        "request",
        "response",
        "answer",
        "message",
        "body",
        "stringvalue",
        "string_value",
        "parts",
        "chunks",
        "candidates",
    }
)

HTML_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})")
HTML_DATE_RE = re.compile(
    r"(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4}),?\s+"
    r"(?:at\s+)?(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?\s*"
    r"(?P<ampm>AM|PM|am|pm)?(?:\s+(?P<tz>[A-Z]{2,4}))?"
)
MONTHS = {name: index for index, name in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1
)}
TZ_OFFSETS = {
    "UTC": 0,
    "GMT": 0,
    "PST": -8,
    "PDT": -7,
    "MST": -7,
    "MDT": -6,
    "CST": -6,
    "CDT": -5,
    "EST": -5,
    "EDT": -4,
}

# ------------------------------------------------------------------ records


@dataclass(frozen=True)
class Turn:
    """One normalized request/response turn from an export."""

    source: str
    conversation_id: str
    title: str
    url: str
    time: str
    request_text: str
    response_text: str
    decoded: str
    raw_hash: str


@dataclass
class ScanStats:
    source: str = ""
    archives: int = 0
    activity_files: int = 0
    ignored_files: int = 0
    events_seen: int = 0
    turns: list[Turn] = field(default_factory=list)
    undecodable: int = 0
    duplicate_events: int = 0
    unparsed_files: int = 0


@dataclass
class ImportSummary:
    scanned: ScanStats
    new_conversations: int = 0
    new_turns: int = 0
    already_imported: int = 0
    written_conversations: int = 0
    written_root: str = ""
    dry_run: bool = False


# ------------------------------------------------------------------ helpers


def normalize_time(value: Any) -> str | None:
    """Normalize any export timestamp to ``YYYY-MM-DDTHH:MM:SSZ`` (UTC)."""

    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if seconds > 1e12:  # microseconds
            seconds /= 1e6
        elif seconds > 1e10:  # milliseconds
            seconds /= 1e3
        try:
            moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    text = str(value).strip()
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _prose_ok(text: str) -> bool:
    return " " in text or len(text) <= 40


def conversation_id_for(url: str, seed: str) -> str:
    match = CONVERSATION_URL_RE.search(url or "")
    if match:
        return match.group(1)
    normalized = _collapse(seed)
    return "local-" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def make_turn(
    *,
    source: str,
    url: str,
    time: str,
    request_text: str,
    response_text: str,
    title: str,
    decoded: str,
    conversation_id: str | None = None,
) -> Turn:
    request_text = request_text.strip()
    response_text = response_text.strip()
    conversation_id = conversation_id or conversation_id_for(url, request_text)
    digest = hashlib.sha256(f"{time}\n{url}\n{request_text}".encode("utf-8")).hexdigest()
    return Turn(
        source=source,
        conversation_id=conversation_id,
        title=_collapse(title) or _collapse(request_text)[:80],
        url=url,
        time=time,
        request_text=request_text,
        response_text=response_text,
        decoded=decoded,
        raw_hash=digest,
    )


# ------------------------------------------------------- incremental JSON read


def _make_reader(stream: BinaryIO):
    """Return a ``read(size) -> str`` callable that never seeks the source.

    Streaming ``tarfile`` members are not seekable, so bytes are decoded
    incrementally instead of being wrapped in :class:`io.TextIOWrapper`.
    """

    if isinstance(stream, io.TextIOBase):

        def read_from_text(size: int) -> str:
            return stream.read(size) or ""

        return read_from_text

    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    first = True

    def read_from_bytes(size: int) -> str:
        nonlocal first
        chunk = stream.read(size)
        if not chunk:
            return ""
        text = chunk if isinstance(chunk, str) else decoder.decode(chunk)
        if first:
            first = False
            if text.startswith("\ufeff"):
                text = text[1:]
        return text

    return read_from_bytes


def iter_json_events(stream: BinaryIO) -> Iterator[Any]:
    """Yield top-level array elements from a JSON file of any size."""

    read_text = _make_reader(stream)
    decoder = json.JSONDecoder()
    buffer = ""
    position = 0
    eof = False
    started = False

    while True:
        while True:
            if position >= len(buffer):
                if eof:
                    return
                chunk = read_text(CHUNK_SIZE)
                if not chunk:
                    eof = True
                    return
                buffer = buffer[position:] + chunk
                position = 0
                continue
            char = buffer[position]
            if char in " \t\r\n,":
                position += 1
                continue
            break

        if not started:
            if char == "[":
                started = True
                position += 1
                continue
            if char == "{":
                rest = buffer[position:] + read_text(-1)
                try:
                    document = json.loads(rest)
                except json.JSONDecodeError:
                    return
                if isinstance(document, dict):
                    yield document
                return
            return

        if char == "]":
            return

        try:
            value, end = decoder.raw_decode(buffer, position)
        except json.JSONDecodeError:
            if eof:
                return
            chunk = read_text(CHUNK_SIZE)
            if not chunk:
                eof = True
                continue
            buffer = buffer[position:] + chunk
            position = 0
            continue
        position = end
        yield value


# ------------------------------------------------------------- blob decoding


def _collect_strings(value: Any, out: list[tuple[int, str]], priority: int = 0, depth: int = 0) -> None:
    if depth > 40:
        return
    if isinstance(value, str):
        text = value.strip()
        if text:
            out.append((priority, text))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            bumped = priority + (1 if str(key).lower() in PREFERRED_TEXT_KEYS else 0)
            _collect_strings(item, out, bumped, depth + 1)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_strings(item, out, priority, depth + 1)


def _text_from_decoded(value: Any) -> str:
    candidates: list[tuple[int, str]] = []
    _collect_strings(value, candidates)
    prose = [(priority, text) for priority, text in candidates if _prose_ok(text)]
    if not prose:
        return ""
    top_priority = max(priority for priority, _ in prose)
    ranked = sorted(
        (item for item in prose if item[0] >= top_priority),
        key=lambda item: len(item[1]),
        reverse=True,
    )
    longest = len(ranked[0][1])
    picked: list[str] = []
    for _, text in ranked[:6]:
        if len(text) < max(8, int(longest * 0.6)):
            continue
        if any(text in existing for existing in picked):
            continue
        picked.append(text)
    return "\n\n".join(picked)


def _salvage_strings(blob: str) -> str:
    found: list[str] = []
    for match in re.finditer(r'"((?:[^"\\]|\\.)*)"', blob):
        raw = match.group(1)
        try:
            text = json.loads(f'"{raw}"')
        except json.JSONDecodeError:
            text = raw
        text = text.strip()
        if _prose_ok(text) and text not in found:
            found.append(text)
    if not found:
        return ""
    return max(found, key=len)


def decode_blob(raw: Any) -> tuple[str, str]:
    """Decode a protobuf-JSON blob into ``(text, status)``."""

    if raw is None:
        return "", "failed"
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return "", "failed"
        if stripped[0] not in "[{":
            return stripped, "full"
        try:
            value: Any = json.loads(stripped)
        except json.JSONDecodeError:
            salvaged = _salvage_strings(stripped)
            return (salvaged, "partial") if salvaged else ("", "failed")
    else:
        value = raw
    text = _text_from_decoded(value)
    return (text, "full") if text else ("", "failed")


def combine_status(request_status: str, response_status: str, request_text: str, response_text: str) -> str:
    if not request_text and not response_text:
        return "failed"
    if request_text and response_text and request_status == "full" and response_status == "full":
        return "full"
    return "partial"


def _clean_detail_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        text, _ = decode_blob(value)
        return text
    if value is None:
        return ""
    return str(value)


# ------------------------------------------------------------------- variant A


def _detail(details: Iterable[Any], wanted: str) -> str:
    for detail in details:
        if not isinstance(detail, dict):
            continue
        name = str(detail.get("name", "")).strip().lower()
        if name.startswith(wanted):
            return _clean_detail_value(detail.get("value"))
    return ""


def _is_product_label(title: str) -> bool:
    return _collapse(title).lower() in PRODUCT_LABELS


def _event_url(event: dict[str, Any]) -> str:
    url = event.get("titleUrl") or ""
    if isinstance(url, str) and url:
        return url
    for detail in event.get("details") or []:
        if isinstance(detail, dict):
            name = str(detail.get("name", "")).lower()
            value = detail.get("value")
            if name in {"url", "link", "from"} and isinstance(value, str) and value.startswith("http"):
                return value
    return ""


def _event_title(event: dict[str, Any]) -> str:
    title = event.get("title")
    if isinstance(title, str) and title and not _is_product_label(title):
        return title
    return ""


def parse_variant_a(event: dict[str, Any], source: str, time: str) -> Turn | None:
    details = [detail for detail in event.get("details") or [] if isinstance(detail, dict)]
    request_text = _detail(details, "request")
    response_text = _detail(details, "response")
    title = _event_title(event)
    if not request_text and title:
        request_text = title
    if not request_text and not response_text:
        return None
    decoded = combine_status("full", "full", request_text, response_text)
    return make_turn(
        source=source,
        url=_event_url(event),
        time=time,
        request_text=request_text,
        response_text=response_text,
        title=title,
        decoded=decoded,
    )


# ------------------------------------------------------------------- variant B


def parse_variant_b(event: dict[str, Any], source: str, time: str) -> list[Turn]:
    interactions = event.get("userInteractions")
    if not isinstance(interactions, list):
        return []
    title = _event_title(event)
    url = _event_url(event)
    turns: list[Turn] = []
    seed = ""
    for item in interactions:
        if not isinstance(item, dict):
            continue
        interaction = item.get("userInteraction", item)
        if not isinstance(interaction, dict):
            continue
        request_text, request_status = decode_blob(interaction.get("request"))
        response_text, response_status = decode_blob(interaction.get("response"))
        if not seed:
            seed = request_text
        decoded = combine_status(request_status, response_status, request_text, response_text)
        if decoded == "failed":
            continue
        turns.append(
            make_turn(
                source=source,
                url=url,
                time=time,
                request_text=request_text,
                response_text=response_text,
                title=title,
                decoded=decoded,
                conversation_id=conversation_id_for(url, seed or request_text),
            )
        )
    return turns


def turns_from_event(event: Any, source: str, stats: ScanStats) -> list[Turn]:
    stats.events_seen += 1
    if not isinstance(event, dict):
        stats.undecodable += 1
        return []
    time = normalize_time(event.get("time") or event.get("timestamp"))
    if time is None:
        stats.undecodable += 1
        return []
    if event.get("userInteractions"):
        turns = parse_variant_b(event, source, time)
        if turns:
            return turns
    turn = parse_variant_a(event, source, time)
    if turn is None:
        stats.undecodable += 1
        return []
    return [turn]


# ------------------------------------------------------------------- HTML


class ActivityHTMLParser(HTMLParser):
    """Collect ``div.outer-cell`` blocks from a Takeout activity HTML file."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.records: list[dict[str, Any]] = []
        self._div_stack: list[bool] = []
        self._active = False
        self._buffer: list[str] = []
        self._urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: (value or "") for name, value in attrs}
        if tag == "div":
            starts_record = not self._active and "outer-cell" in attributes.get("class", "")
            self._div_stack.append(starts_record)
            if starts_record:
                self._active = True
                self._buffer = []
                self._urls = []
            elif self._active:
                self._buffer.append("\n")
        elif self._active:
            if tag in {"br", "p", "li", "tr", "h1", "h2", "h3", "h4"}:
                self._buffer.append("\n")
            elif tag == "a":
                href = attributes.get("href", "")
                if href.startswith("http"):
                    self._urls.append(href)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div":
            if not self._div_stack:
                return
            if self._div_stack.pop():
                self._finish()
        elif self._active and tag in {"p", "li", "tr", "td", "h1", "h2", "h3", "h4"}:
            self._buffer.append("\n")

    def handle_data(self, data: str) -> None:
        if self._active:
            self._buffer.append(data)

    def _finish(self) -> None:
        self.records.append({"text": "".join(self._buffer), "urls": list(self._urls)})
        self._active = False
        self._buffer = []
        self._urls = []


def _html_time(line: str) -> tuple[str | None, str]:
    iso = HTML_ISO_RE.search(line)
    if iso:
        return normalize_time(iso.group(0)), _collapse(line[: iso.start()] + line[iso.end() :])
    match = HTML_DATE_RE.search(line)
    if not match:
        return None, line
    month = MONTHS.get(match.group("mon"))
    if month is None:
        return None, line
    hour = int(match.group("hour")) % 12
    marker = (match.group("ampm") or "").upper()
    if marker == "PM":
        hour += 12
    offset_hours = TZ_OFFSETS.get((match.group("tz") or "UTC").upper(), 0)
    try:
        moment = datetime(
            int(match.group("year")),
            month,
            int(match.group("day")),
            hour,
            int(match.group("minute")),
            int(match.group("second") or 0),
            tzinfo=timezone(timedelta(hours=offset_hours)),
        )
    except ValueError:
        return None, line
    cleaned = _collapse(line[: match.start()] + line[match.end() :])
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), cleaned


def parse_activity_html(text: str, source: str) -> list[Turn]:
    parser = ActivityHTMLParser()
    parser.feed(text)
    parser.close()
    turns: list[Turn] = []
    for record in parser.records:
        lines = [_collapse(line) for line in record["text"].split("\n")]
        lines = [line for line in lines if line]
        if not lines:
            continue
        time = None
        keep: list[str] = []
        for line in lines:
            parsed, cleaned = _html_time(line)
            if parsed and time is None:
                time = parsed
                line = cleaned
                if not line:
                    continue
            keep.append(line)
        keep = [line for line in keep if line.lower() not in PRODUCT_LABELS]
        if time is None or not keep:
            continue
        url = next(
            (candidate for candidate in record["urls"] if CONVERSATION_URL_RE.search(candidate)),
            "",
        )
        turns.append(
            make_turn(
                source=source,
                url=url,
                time=time,
                request_text="\n".join(keep),
                response_text="",
                title="",
                decoded="html",
            )
        )
    return turns


# ------------------------------------------------------------- archive scan


def activity_member(name: str) -> tuple[str, str] | None:
    normalized = name.replace("\\", "/").lstrip("./")
    lower = normalized.lower()
    if "my activity/" not in lower:
        return None
    match = ACTIVITY_MEMBER_RE.search(normalized)
    if not match:
        return None
    product = match.group("product").strip()
    kind = match.group("kind").lower()
    return product, kind


def source_for_product(product: str) -> str | None:
    return PRODUCT_SOURCES.get(_collapse(product).lower())


def _consume_member(
    member_name: str,
    kind: str,
    product: str,
    stream: BinaryIO,
    stats: ScanStats,
    limit: int | None,
) -> None:
    source = source_for_product(product)
    if source is None:
        stats.ignored_files += 1
        return
    stats.activity_files += 1
    if kind == "html":
        text = stream.read().decode("utf-8", errors="replace")
        turns = parse_activity_html(text, source)
        for turn in turns:
            if limit is not None and len(stats.turns) >= limit:
                return
            stats.turns.append(turn)
        return
    events_before = stats.events_seen
    for event in iter_json_events(stream):
        if limit is not None and stats.events_seen >= limit:
            return
        stats.turns.extend(turns_from_event(event, source, stats))
    if stats.events_seen == events_before:
        stats.unparsed_files += 1


def _scan_directory(root: Path, stats: ScanStats, limit: int | None) -> None:
    files = sorted(path for path in root.rglob("*") if path.is_file())
    for path in files:
        member = activity_member(path.relative_to(root).as_posix())
        if member is None:
            continue
        product, kind = member
        if source_for_product(product) is None:
            stats.ignored_files += 1
            continue
        with path.open("rb") as stream:
            _consume_member(path.as_posix(), kind, product, stream, stats, limit)
        if limit is not None and len(stats.turns) >= limit:
            return


def _scan_zip(path: Path, stats: ScanStats, limit: int | None) -> None:
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            member = activity_member(info.filename)
            if member is None:
                continue
            product, kind = member
            if source_for_product(product) is None:
                stats.ignored_files += 1
                continue
            with archive.open(info) as stream:
                _consume_member(info.filename, kind, product, stream, stats, limit)
            if limit is not None and len(stats.turns) >= limit:
                return


def _scan_tar(path: Path, stats: ScanStats, limit: int | None) -> None:
    with tarfile.open(path, mode="r|*") as archive:
        for member in archive:
            if not member.isfile():
                continue
            matched = activity_member(member.name)
            if matched is None:
                continue
            product, kind = matched
            if source_for_product(product) is None:
                stats.ignored_files += 1
                continue
            stream = archive.extractfile(member)
            if stream is None:
                continue
            with stream:
                _consume_member(member.name, kind, product, stream, stats, limit)
            if limit is not None and len(stats.turns) >= limit:
                return


def scan_source(source: Path, limit: int | None = None) -> ScanStats:
    """Scan one archive or extracted Takeout directory into normalized turns."""

    stats = ScanStats(source=str(source))
    if not source.exists():
        raise FileNotFoundError(f"archive not found: {source}")
    if source.is_dir():
        stats.archives = 1
        _scan_directory(source, stats, limit)
    elif source.is_file() and zipfile.is_zipfile(source):
        stats.archives = 1
        _scan_zip(source, stats, limit)
    elif source.is_file():
        stats.archives = 1
        try:
            _scan_tar(source, stats, limit)
        except tarfile.TarError as error:
            raise ValueError(
                f"{source} is neither a readable zip nor a tar archive ({error}); pass the .zip/.tgz or an extracted directory"
            ) from error
    else:
        raise ValueError(f"unsupported source: {source}")
    return stats


# --------------------------------------------------------------- import run


def _group_turns(turns: Iterable[Turn]) -> dict[str, list[Turn]]:
    grouped: dict[str, list[Turn]] = {}
    for turn in turns:
        grouped.setdefault(store.conversation_key(turn.source, turn.conversation_id), []).append(turn)
    for items in grouped.values():
        items.sort(key=lambda turn: turn.time)
    return grouped


def _messages_for_turns(turns: Iterable[Turn]) -> list[store.Message]:
    messages: list[store.Message] = []
    for turn in turns:
        if turn.request_text:
            messages.append(store.Message(role="user", time=turn.time, text=turn.request_text, decoded=turn.decoded))
        if turn.response_text:
            messages.append(
                store.Message(role="assistant", time=turn.time, text=turn.response_text, decoded=turn.decoded)
            )
    messages.sort(key=lambda message: (message.time, 0 if message.role == "user" else 1))
    return messages


def _merge_messages(existing: Iterable[store.Message], new: Iterable[store.Message]) -> list[store.Message]:
    merged: list[store.Message] = []
    seen: set[tuple[str, str, str]] = set()
    for message in list(existing) + list(new):
        key = (message.role, message.time, message.text)
        if key in seen:
            continue
        seen.add(key)
        merged.append(message)
    merged.sort(key=lambda message: (message.time, 0 if message.role == "user" else 1))
    return merged


def _conversation_from(turns: list[Turn]) -> store.Conversation:
    ordered = sorted(turns, key=lambda turn: turn.time)
    first = ordered[0]
    return store.Conversation(
        source=first.source,
        conversation_id=first.conversation_id,
        title=first.title,
        url=first.url,
        messages=_messages_for_turns(ordered),
    )


def import_takeout(
    source: Path,
    out: Path,
    *,
    dry_run: bool = False,
    limit: int | None = None,
) -> ImportSummary:
    stats = scan_source(source, limit)
    cursor = store.load_cursor(out)
    known_turns: dict[str, Any] = cursor["turns"]
    known_conversations: dict[str, Any] = cursor["conversations"]

    fresh: list[Turn] = []
    seen_hashes: set[str] = set()
    already = 0
    undecodable = 0
    for turn in stats.turns:
        if turn.decoded == "failed" or (not turn.request_text and not turn.response_text):
            undecodable += 1
            continue
        if turn.raw_hash in seen_hashes:
            stats.duplicate_events += 1
            continue
        if turn.raw_hash in known_turns:
            already += 1
            seen_hashes.add(turn.raw_hash)
            continue
        seen_hashes.add(turn.raw_hash)
        fresh.append(turn)

    grouped = _group_turns(fresh)
    new_conversations = sum(1 for key in grouped if key not in known_conversations)
    summary = ImportSummary(
        scanned=stats,
        new_conversations=new_conversations,
        new_turns=len(fresh),
        already_imported=already,
        dry_run=dry_run,
    )
    summary.scanned.undecodable += undecodable

    summary.written_root = str(out)
    if dry_run:
        return summary
    if not fresh:
        store.ensure_readme(out)
        return summary

    imported_at = store.utc_now()
    for key, turns in grouped.items():
        conversation = _conversation_from(turns)
        known = known_conversations.get(key) or {}
        relpath = known.get("path") or store.conversation_relpath(
            conversation.source, conversation.conversation_id, conversation.started_at
        )
        existing_messages: list[store.Message] = []
        path = out / relpath
        if path.exists():
            try:
                _, existing_messages = store.parse_conversation_md(path.read_text(encoding="utf-8"))
            except OSError:
                existing_messages = []
        conversation.messages = _merge_messages(existing_messages, conversation.messages)
        if known.get("title") and not conversation.title:
            conversation.title = known["title"]
        if known.get("url") and not conversation.url:
            conversation.url = known["url"]

        text = store.write_conversation(out, conversation, relpath, imported_at)
        transcript = text.split("\n---\n", 1)[-1]
        known_conversations[key] = {
            "source": conversation.source,
            "conversation_id": conversation.conversation_id,
            "title": conversation.title,
            "url": conversation.url,
            "path": relpath,
            "started_at": conversation.started_at,
            "ended_at": conversation.ended_at,
            "turn_count": conversation.turn_count,
            "first_prompt": store.first_prompt(conversation),
            "content_sha256": store.content_sha256(transcript),
            "imported_at": imported_at,
        }
        for turn in turns:
            known_turns[turn.raw_hash] = {"conversation": key, "time": turn.time}
        summary.written_conversations += 1

    if not dry_run:
        cursor["archives"].append(
            {
                "source": str(source),
                "imported_at": imported_at,
                "activity_files": summary.scanned.activity_files,
                "events_seen": summary.scanned.events_seen,
                "new_turns": summary.new_turns,
                "new_conversations": summary.new_conversations,
            }
        )
        cursor["archives"] = cursor["archives"][-50:]
        store.save_cursor(out, cursor)
        store.write_index(out, cursor)
        store.ensure_readme(out)
        summary.written_root = str(out)
    return summary


# ------------------------------------------------------------------- output


def format_summary(summary: ImportSummary) -> str:
    stats = summary.scanned
    lines = [
        f"source: {stats.source}",
        f"  archives scanned: {stats.archives}",
        f"  activity files: {stats.activity_files} (ignored from other products: {stats.ignored_files})",
        f"  events seen: {stats.events_seen}",
        f"  turns decoded: {len(stats.turns)}",
        f"  undecodable/skipped: {stats.undecodable}",
        f"  duplicate events in scan: {stats.duplicate_events}",
        f"  unparsed activity files: {stats.unparsed_files}",
        f"  already imported: {summary.already_imported}",
        f"  new conversations: {summary.new_conversations}",
        f"  new turns: {summary.new_turns}",
    ]
    if summary.dry_run:
        lines.append("dry-run: nothing written")
    elif not summary.written_conversations:
        lines.append(f"written: nothing new under {summary.written_root}")
    else:
        lines.append(f"written: {summary.written_conversations} conversation files under {summary.written_root}")
        lines.append(f"index: {store.index_path(Path(summary.written_root))}")
    return "\n".join(lines)


def _warn_if_inside_repository(out: Path) -> None:
    for parent in [out, *out.parents]:
        if (parent / ".git").exists():
            print(
                f"warning: memory root {out} is inside a git checkout ({parent}); "
                "imported chat data is personal and must stay out of commits",
                file=sys.stderr,
            )
            return


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chat_import.takeout",
        description="Import Google Takeout chat activity into Donna's memory store.",
    )
    parser.add_argument(
        "--zip",
        dest="archive",
        required=True,
        metavar="ARCHIVE",
        help="Takeout .zip, .tgz/.tar.gz, or an already-extracted Takeout directory",
    )
    parser.add_argument(
        "--out",
        default=str(store.DEFAULT_MEMORY_ROOT),
        metavar="DIR",
        help=f"memory root to write into (default: {store.DEFAULT_MEMORY_ROOT})",
    )
    parser.add_argument("--dry-run", action="store_true", help="report counts and write nothing")
    parser.add_argument("--limit", type=int, default=None, metavar="N", help="stop after N activity events")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    archive = Path(os.path.expanduser(args.archive))
    out = Path(os.path.expanduser(args.out))
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be a positive integer")
    try:
        _warn_if_inside_repository(out)
        summary = import_takeout(archive, out, dry_run=args.dry_run, limit=args.limit)
    except (FileNotFoundError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(format_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
