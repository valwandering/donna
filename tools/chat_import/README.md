# `tools/chat_import/` — Google Takeout chat importer & memory search

`uv`-managed Python >=3.11 CLI (stdlib only at runtime) that turns a Google
Takeout export of AI chat activity into Donna's durable memory store: one
Markdown transcript per conversation, a scan index, and a dependency-free search
helper. Part of the Donna memory backbone described in
[`tools/README.md`](../README.md); repository hygiene rules live in
[`CONTRIBUTING.md`](../../CONTRIBUTING.md).

## Privacy boundary

Imported chat content is personal data. The default output is the Captain's Capy
Drive (`~/.capy/drive/captain-captain/memory`), outside any checkout, and raw
archives are never copied into the repository or into memory state files. If
`--out` points inside a git checkout the importer warns on `stderr`; `memory/`
and Takeout archive extensions are also git-ignored as a backstop.

## Usage

```bash
# Report what a Takeout archive would add; writes nothing
uv run --project tools/chat_import python -m chat_import.takeout --zip ~/Downloads/takeout.zip --dry-run

# Import into the default Captain Drive memory store
uv run --project tools/chat_import python -m chat_import.takeout --zip ~/Downloads/takeout.tgz

# Import somewhere else, or sample the first N activity events
uv run --project tools/chat_import python -m chat_import.takeout --zip ./Takeout --out /tmp/memory --limit 50

# Search the imported memory
uv run --project tools/chat_import python -m chat_import.search --query "solar inverter"
```

`--zip` accepts a `.zip`, a `.tgz`/`.tar.gz`, or an already-extracted Takeout
directory. `--out` defaults to `~/.capy/drive/captain-captain/memory`.

## What it reads

Only AI chat activity is imported; Search, Chrome, YouTube, and other Takeout
products are counted as ignored.

| Takeout path | Source slug |
| --- | --- |
| `My Activity/Gemini Apps/MyActivity.json` (or `.html`) | `gemini` |
| `My Activity/Bard/MyActivity.json` (or `.html`) | `bard` |
| `My Activity/AI Studio/MyActivity.json` (or `.html`) | `ai-studio` |

Event shapes handled, per [portable-ai-memory.org](https://portable-ai-memory.org/providers/google/):

- **Variant A** — top-level `details[]` with `Request`/`Response` values.
- **Variant B** — `userInteractions[].userInteraction.request` / `.response` as
  protobuf-JSON strings. Blobs are decoded best-effort by walking the decoded
  JSON for human-readable strings; an unparseable blob is salvaged by quoted-string
  recovery and recorded as `partial`, an unusable one as `failed`.
- **HTML fallback** — `MyActivity.html` parsed with `html.parser`, recovering the
  prompt, best-effort timestamp, and conversation link; recorded as `html`.

Records with `decoded` other than `full` carry a `> [!note]` callout in the
Markdown, and partial/failed turns are counted in the import summary.

Archives are opened read-only. Zip and tar members are streamed one entry at a
time, and the activity JSON is decoded element by element, so a multi-gigabyte
export never has to fit in memory.

## Output layout

The memory root (written once, refreshed only when it carries the generated
marker) contains `README.md` describing the canonical layout. Imports add:

```
chats/<source>/<YYYY-MM>/<conversation_id>.md
chats/_index.jsonl
.state/chat_import_index.json
```

- `conversation_id` comes from a `https://gemini.google.com/app/c/<id>` (or
  `bard.google.com/chat/<id>`) link; without a link it is
  `local-<sha256(first request)[:16]>`, so identical prompts group together.
- Each transcript has YAML-ish frontmatter (`source`, `conversation_id`, `title`,
  `url`, `started_at`, `ended_at`, `turn_count`, `imported_at`,
  `content_sha256`) followed by `### User — <iso time>` / `### Assistant — <iso
  time>` sections sorted by time.
- `chats/_index.jsonl` holds one JSON line per conversation for fast scanning
  without opening files.
- `.state/chat_import_index.json` is the dedupe cursor: a `sha256(time, url,
  request)` hash per imported turn plus per-conversation metadata.

## Deduplication and incremental imports

Dedupe is per turn by `raw_hash = sha256(request + time + url)`. Re-running the
same archive adds nothing; a newer archive adds only unseen turns, and those are
merged into the existing transcript by re-reading the Markdown the importer
wrote. Deleting a conversation file does not un-import it — remove its entry from
`.state/chat_import_index.json` to force a rebuild.

## Search

`chat_import.search` streams `_index.jsonl` for the conversation list and then
each conversation file one at a time. Every whitespace-separated query term (or
quoted phrase) matches case-insensitively; hits are ranked by distinct terms
matched, then occurrence count, with a title bonus, and printed with path, date,
turn count, and a snippet from the transcript body (never the frontmatter).

## Tests

```bash
cd tools/chat_import && uv run --project . pytest -v
```

Fixtures are built synthetically in `tmp_path` — variant A, variant B protobuf
blobs, partial/failed blobs, HTML fallback, multi-product archives, `.tgz` and
extracted directories, idempotent and incremental imports, grouping, `--limit`,
dry-run, and search. No real chat data is used anywhere in the tests.
