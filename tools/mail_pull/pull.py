#!/usr/bin/env python3
"""Strict read-only mail pull and .eml normalizer for donna rental operations.

Reads local .eml drops or an IMAP folder (enforcing readonly=True and BODY.PEEK[]),
classifies messages into rental categories, deduplicates via .state/mail_pull_cursor.json,
and writes concise Markdown + YAML frontmatter items into inbox/.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import email
from email import policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import imaplib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Protocol


FORBIDDEN_IMAP_METHODS = frozenset({
    "append",
    "copy",
    "create",
    "delete",
    "deleteacl",
    "expunge",
    "move",
    "rename",
    "setacl",
    "setannotation",
    "setquota",
    "store",
})

FORBIDDEN_UID_COMMANDS = frozenset({
    "COPY",
    "DELETE",
    "EXPUNGE",
    "MOVE",
    "STORE",
})

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.example.json"


class IMAPTransport(Protocol):
    def login(self, user: str, password: str) -> tuple[str, list[Any]]: ...
    def select(self, mailbox: str = "INBOX", readonly: bool = True) -> tuple[str, list[Any]]: ...
    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]: ...
    def close(self) -> tuple[str, list[Any]]: ...
    def logout(self) -> tuple[str, list[Any]]: ...


class ReadOnlyIMAPGuard:
    """Wraps an IMAP connection and forbids any mutating command or non-PEEK body fetch."""

    def __init__(self, client: Any) -> None:
        object.__setattr__(self, "_client", client)

    def login(self, user: str, password: str) -> tuple[str, list[Any]]:
        return self._client.login(user, password)

    def select(self, mailbox: str = "INBOX", readonly: bool = True) -> tuple[str, list[Any]]:
        if readonly is not True:
            raise PermissionError("donna mail_pull strictly requires select(..., readonly=True).")
        status, data = self._client.select(mailbox, readonly=True)
        if status != "OK":
            raise RuntimeError(f"IMAP select failed for mailbox {mailbox!r}: {status}")
        return status, data

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        cmd_upper = command.strip().upper()
        if cmd_upper in FORBIDDEN_UID_COMMANDS:
            raise PermissionError(f"Mutating IMAP UID command {cmd_upper!r} is prohibited in donna.")
        if cmd_upper == "FETCH":
            joined = " ".join(args).upper()
            if "FLAGS.SILENT" in joined or "+FLAGS" in joined or "-FLAGS" in joined:
                raise PermissionError("Mutating IMAP flags during FETCH is prohibited in donna.")
            if "BODY[" in joined and "BODY.PEEK[" not in joined:
                raise PermissionError("IMAP FETCH must use BODY.PEEK[] to preserve unread state.")
        return self._client.uid(command, *args)

    def fetch(self, message_set: str, message_parts: str) -> tuple[str, list[Any]]:
        parts_upper = message_parts.upper()
        if "BODY[" in parts_upper and "BODY.PEEK[" not in parts_upper:
            raise PermissionError("IMAP FETCH must use BODY.PEEK[] to preserve unread state.")
        return self._client.fetch(message_set, message_parts)

    def close(self) -> tuple[str, list[Any]]:
        return self._client.close()

    def logout(self) -> tuple[str, list[Any]]:
        return self._client.logout()

    def __getattr__(self, name: str) -> Any:
        if name.lower() in FORBIDDEN_IMAP_METHODS:
            raise PermissionError(f"Mutating IMAP method {name!r} is prohibited in donna.")
        return getattr(self._client, name)


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip_depth += 1
        elif tag in {"p", "br", "div", "li", "tr"}:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def text(self) -> str:
        return "".join(self._chunks)


@dataclass(frozen=True)
class NormalizedMail:
    source: str
    message_id: str
    sha256: str
    date_iso: str
    date_prefix: str
    sender: str
    recipient: str
    subject: str
    categories: list[str]
    attachments: list[str]
    excerpt: str

    @property
    def dedupe_keys(self) -> list[str]:
        keys = [f"sha256:{self.sha256}"]
        if self.message_id:
            keys.append(f"msgid:{self.message_id}")
        return keys

    def filename(self) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", self.subject.lower()).strip("-") or "untitled"
        slug = slug[:48].rstrip("-")
        return f"{self.date_prefix}-{self.sha256[:8]}-{slug}.md"


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _strip_reply_bloat(text: str, max_chars: int) -> str:
    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith(">"):
            continue
        if re.match(r"^On .+ wrote:$", line, flags=re.IGNORECASE):
            break
        if re.match(r"^-{3,}\s*Original Message\s*-{3,}$", line, flags=re.IGNORECASE):
            break
        cleaned_lines.append(line)

    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines)).strip()
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


def _extract_body_and_attachments(msg: EmailMessage) -> tuple[str, list[str]]:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = part.get_content_disposition()
            filename = part.get_filename()
            if filename or disposition == "attachment":
                attachments.append(filename or "unnamed-attachment")
                continue
            ctype = part.get_content_type()
            try:
                content = part.get_content()
            except Exception:
                payload = part.get_payload(decode=True) or b""
                content = payload.decode("utf-8", errors="replace")
            if not isinstance(content, str):
                continue
            if ctype == "text/plain":
                plain_parts.append(content)
            elif ctype == "text/html":
                parser = _HTMLTextExtractor()
                parser.feed(content)
                html_parts.append(parser.text())
    else:
        ctype = msg.get_content_type()
        try:
            content = msg.get_content()
        except Exception:
            payload = msg.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if isinstance(content, str):
            if ctype == "text/html":
                parser = _HTMLTextExtractor()
                parser.feed(content)
                html_parts.append(parser.text())
            else:
                plain_parts.append(content)

    body = "\n".join(plain_parts).strip() or "\n".join(html_parts).strip()
    return body, attachments


def classify_message(
    sender: str,
    subject: str,
    body: str,
    attachments: list[str],
    category_rules: dict[str, dict[str, list[str]]],
) -> list[str]:
    sender_l = sender.lower()
    subject_l = subject.lower()
    haystack_l = f"{subject_l}\n{body.lower()}\n{' '.join(attachments).lower()}"

    matched: list[str] = []
    for category, rules in category_rules.items():
        senders = [s.lower() for s in rules.get("senders", [])]
        subjects = [s.lower() for s in rules.get("subjects", [])]
        keywords = [k.lower() for k in rules.get("keywords", [])]
        if (
            any(token in sender_l for token in senders)
            or any(token in subject_l for token in subjects)
            or any(token in haystack_l for token in keywords)
        ):
            matched.append(category)

    return matched or ["unclassified"]


def normalize_raw_email(
    raw_bytes: bytes,
    source: str,
    config: dict[str, Any],
) -> NormalizedMail:
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    msg = email.message_from_bytes(raw_bytes, policy=policy.default)

    message_id = str(msg.get("Message-ID", "")).strip()
    sender = str(msg.get("From", "")).strip()
    recipient = str(msg.get("To", "")).strip()
    subject = str(msg.get("Subject", "(no subject)")).strip() or "(no subject)"

    raw_date = str(msg.get("Date", "")).strip()
    parsed_dt: datetime | None = None
    if raw_date:
        try:
            parsed_dt = parsedate_to_datetime(raw_date)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        except Exception:
            parsed_dt = None
    if parsed_dt is None:
        parsed_dt = datetime.now(timezone.utc)

    date_iso = parsed_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    date_prefix = parsed_dt.astimezone(timezone.utc).strftime("%Y-%m-%d")

    body, attachments = _extract_body_and_attachments(msg)
    max_chars = int(config.get("normalization", {}).get("max_excerpt_chars", 600))
    excerpt = _strip_reply_bloat(body, max_chars=max_chars)
    categories = classify_message(
        sender=sender,
        subject=subject,
        body=excerpt,
        attachments=attachments,
        category_rules=config.get("categories", {}),
    )

    return NormalizedMail(
        source=source,
        message_id=message_id,
        sha256=sha256_hex,
        date_iso=date_iso,
        date_prefix=date_prefix,
        sender=sender,
        recipient=recipient,
        subject=subject,
        categories=categories,
        attachments=attachments,
        excerpt=excerpt,
    )


def _yaml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def render_markdown(item: NormalizedMail) -> str:
    categories_yaml = ", ".join(_yaml_quote(c) for c in item.categories)
    attachments_yaml = ", ".join(_yaml_quote(a) for a in item.attachments)
    excerpt_body = item.excerpt if item.excerpt else "_(No plain-text body)_"
    return (
        "---\n"
        f"source: {_yaml_quote(item.source)}\n"
        f"message_id: {_yaml_quote(item.message_id)}\n"
        f"sha256: {_yaml_quote(item.sha256)}\n"
        f"date: {_yaml_quote(item.date_iso)}\n"
        f"from: {_yaml_quote(item.sender)}\n"
        f"to: {_yaml_quote(item.recipient)}\n"
        f"subject: {_yaml_quote(item.subject)}\n"
        f"categories: [{categories_yaml}]\n"
        f"attachments: [{attachments_yaml}]\n"
        "---\n\n"
        f"# {item.subject}\n\n"
        "## Concise Excerpt\n\n"
        f"{excerpt_body}\n"
    )


def load_cursor(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return {"seen_keys": [], "last_run_utc": None}
    with state_file.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return {
        "seen_keys": list(data.get("seen_keys", [])),
        "last_run_utc": data.get("last_run_utc"),
    }


def save_cursor(state_file: Path, seen_keys: set[str]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "seen_keys": sorted(seen_keys),
        "last_run_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with state_file.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def ingest_raw_messages(
    raw_items: list[tuple[str, bytes]],
    config: dict[str, Any],
    inbox_dir: Path,
    state_file: Path,
    dry_run: bool = False,
) -> dict[str, Any]:
    cursor = load_cursor(state_file)
    seen_keys: set[str] = set(cursor["seen_keys"])
    only_matched = bool(config.get("normalization", {}).get("only_matched", False))

    written: list[dict[str, Any]] = []
    skipped_duplicates = 0
    skipped_unmatched = 0

    for source_label, raw_bytes in raw_items:
        item = normalize_raw_email(raw_bytes, source=source_label, config=config)
        if any(key in seen_keys for key in item.dedupe_keys):
            skipped_duplicates += 1
            continue
        if only_matched and item.categories == ["unclassified"]:
            skipped_unmatched += 1
            continue

        target_path = inbox_dir / item.filename()
        if not dry_run:
            inbox_dir.mkdir(parents=True, exist_ok=True)
            target_path.write_text(render_markdown(item), encoding="utf-8")
            seen_keys.update(item.dedupe_keys)
        else:
            seen_keys.update(item.dedupe_keys)

        written.append({
            "path": str(target_path),
            "subject": item.subject,
            "categories": item.categories,
            "sha256": item.sha256[:12],
        })

    if not dry_run:
        save_cursor(state_file, seen_keys)

    return {
        "dry_run": dry_run,
        "processed": len(raw_items),
        "ingested": len(written),
        "skipped_duplicates": skipped_duplicates,
        "skipped_unmatched": skipped_unmatched,
        "items": written,
    }


def collect_local_eml(local_dir: Path) -> list[tuple[str, bytes]]:
    if not local_dir.exists():
        raise FileNotFoundError(f"Local .eml directory does not exist: {local_dir}")
    eml_files = sorted(p for p in local_dir.rglob("*.eml") if p.is_file())
    return [(f"local:{p.name}", p.read_bytes()) for p in eml_files]


def fetch_imap_readonly(
    config: dict[str, Any],
    imap_factory: Any = None,
) -> list[tuple[str, bytes]]:
    imap_cfg = config.get("imap", {})
    host = imap_cfg.get("host", "")
    port = int(imap_cfg.get("port", 993))
    username = imap_cfg.get("username", "")
    password_env = imap_cfg.get("password_env", "DONNA_IMAP_PASSWORD")
    folder = imap_cfg.get("folder", "INBOX")
    criteria = imap_cfg.get("search_criteria", "ALL")
    max_messages = int(imap_cfg.get("max_messages", 50))

    password = os.environ.get(password_env, "")
    if not password and imap_factory is None:
        raise RuntimeError(
            f"Missing IMAP password environment variable {password_env!r}. "
            "Never hardcode secrets in config JSON."
        )

    raw_client = imap_factory(host, port) if imap_factory is not None else imaplib.IMAP4_SSL(host, port)
    client = ReadOnlyIMAPGuard(raw_client)

    results: list[tuple[str, bytes]] = []
    try:
        client.login(username, password)
        client.select(folder, readonly=True)
        status, data = client.uid("SEARCH", criteria)
        if status != "OK" or not data or not data[0]:
            return []
        uids = data[0].decode("ascii", errors="ignore").split()
        for uid in uids[-max_messages:]:
            f_status, f_data = client.uid("FETCH", uid, "(BODY.PEEK[])")
            if f_status != "OK" or not f_data:
                continue
            for entry in f_data:
                if isinstance(entry, tuple) and len(entry) >= 2 and isinstance(entry[1], (bytes, bytearray)):
                    results.append((f"imap:{folder}:uid-{uid}", bytes(entry[1])))
    finally:
        try:
            client.close()
        except Exception:
            pass
        try:
            client.logout()
        except Exception:
            pass

    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only IMAP and local .eml mail normalizer for donna."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to JSON configuration (defaults to tools/mail_pull/config.example.json).",
    )
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument(
        "--local-dir",
        type=Path,
        help="Directory containing exported .eml files to normalize.",
    )
    source_group.add_argument(
        "--imap",
        action="store_true",
        help="Pull from IMAP in strict read-only mode (select(..., readonly=True)).",
    )
    parser.add_argument(
        "--inbox-dir",
        type=Path,
        default=None,
        help="Override target inbox directory (defaults to config paths.inbox_dir).",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=None,
        help="Override cursor file path (defaults to config paths.state_file).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Classify and report items without writing inbox files or updating cursor state.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(args.config)

    paths_cfg = config.get("paths", {})
    inbox_dir = args.inbox_dir or Path(paths_cfg.get("inbox_dir", "inbox"))
    state_file = args.state_file or Path(paths_cfg.get("state_file", ".state/mail_pull_cursor.json"))

    if args.local_dir is not None:
        raw_items = collect_local_eml(args.local_dir)
    else:
        raw_items = fetch_imap_readonly(config)

    summary = ingest_raw_messages(
        raw_items=raw_items,
        config=config,
        inbox_dir=inbox_dir,
        state_file=state_file,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
