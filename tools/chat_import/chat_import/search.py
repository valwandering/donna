"""Dependency-free search over Donna's imported chat memory.

Scans ``<out>/_index.jsonl`` for the conversation list, then streams each
conversation file one at a time (never all at once) to rank case-insensitive
term matches and return a short snippet around the first hit.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Any, Iterable, Iterator

from . import store

SNIPPET_RADIUS = 90
HEADING_RE = re.compile(r"(?m)^### (User|Assistant) \u2014 \S+\s*$")
CALLOUT_RE = re.compile(r"(?m)^>.*$")


def parse_terms(query: str) -> list[str]:
    try:
        tokens = shlex.split(query)
    except ValueError:
        tokens = query.split()
    terms: list[str] = []
    for token in tokens:
        cleaned = token.strip().lower()
        if cleaned and cleaned not in terms:
            terms.append(cleaned)
    return terms


def _plain_body(text: str) -> str:
    """Strip frontmatter, turn headings, and decode callouts for readable hits."""

    body = text.split("\n---\n", 1)[-1] if text.startswith("---\n") else text
    body = HEADING_RE.sub(r"\1:", body)
    body = CALLOUT_RE.sub("", body)
    return body


def _snippet(text: str, terms: Iterable[str]) -> str:
    lowered = text.lower()
    positions = [lowered.find(term) for term in terms]
    positions = [position for position in positions if position >= 0]
    if not positions:
        return ""
    start = max(0, min(positions) - SNIPPET_RADIUS)
    end = min(len(text), min(positions) + SNIPPET_RADIUS)
    excerpt = " ".join(text[start:end].split())
    if start > 0:
        excerpt = "\u2026" + excerpt
    if end < len(text):
        excerpt += "\u2026"
    return excerpt


def _candidates(root: Path) -> Iterator[dict[str, Any]]:
    rows = store.read_index(root)
    if rows:
        yield from rows
        return
    chats = root / store.CHATS_DIRNAME
    if not chats.exists():
        return
    for path in sorted(chats.rglob("*.md")):
        yield {
            "conversation_id": path.stem,
            "source": path.parent.parent.name,
            "title": "",
            "started_at": "",
            "ended_at": "",
            "turn_count": 0,
            "path": path.relative_to(root).as_posix(),
            "first_prompt": "",
        }


def search(root: Path, query: str, limit: int = 20) -> list[dict[str, Any]]:
    terms = parse_terms(query)
    if not terms or not root.exists():
        return []
    hits: list[dict[str, Any]] = []
    for row in _candidates(root):
        relpath = row.get("path") or ""
        if not relpath:
            continue
        path = root / relpath
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        body = _plain_body(text)
        lowered = body.lower()
        occurrences = 0
        matched: list[str] = []
        for term in terms:
            count = lowered.count(term)
            if count:
                matched.append(term)
                occurrences += count
        if not matched:
            continue
        title = row.get("title") or ""
        title_bonus = 10 * sum(1 for term in matched if term in title.lower())
        score = len(matched) * 100 + occurrences + title_bonus
        hits.append(
            {
                "path": relpath,
                "title": title,
                "started_at": row.get("started_at", ""),
                "source": row.get("source", ""),
                "conversation_id": row.get("conversation_id", ""),
                "turn_count": row.get("turn_count", 0),
                "matched_terms": matched,
                "occurrences": occurrences,
                "score": score,
                "snippet": _snippet(body, matched),
            }
        )
    hits.sort(key=lambda hit: (-hit["score"], hit["started_at"], hit["path"]))
    return hits[:limit]


def format_hits(hits: list[dict[str, Any]], query: str, term_count: int) -> str:
    if not hits:
        return f'no matches for "{query}"'
    lines = [f'{len(hits)} hit(s) for "{query}"']
    for index, hit in enumerate(hits, start=1):
        header = (
            f"{index}. {hit['path']} \u2014 {hit['title'] or hit['conversation_id']} "
            f"({hit['started_at'] or 'undated'}, {hit['turn_count']} turns, "
            f"{len(hit['matched_terms'])}/{term_count} terms, score {hit['score']})"
        )
        lines.append(header)
        if hit["snippet"]:
            lines.append(f"   {hit['snippet']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chat_import.search",
        description="Search Donna's imported chat memory.",
    )
    parser.add_argument("--query", required=True, help="case-insensitive terms (quote multi-word phrases)")
    parser.add_argument(
        "--out",
        default=str(store.DEFAULT_MEMORY_ROOT),
        metavar="DIR",
        help=f"memory root to search (default: {store.DEFAULT_MEMORY_ROOT})",
    )
    parser.add_argument("--limit", type=int, default=20, metavar="N", help="maximum hits to print")
    parser.add_argument("--json", action="store_true", help="print hits as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be a positive integer")
    root = Path(os.path.expanduser(args.out))
    try:
        hits = search(root, args.query, limit=args.limit)
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(hits, indent=2, ensure_ascii=False))
    else:
        print(format_hits(hits, args.query, len(parse_terms(args.query))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
