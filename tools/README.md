# Tooling, Runtime & Automation Contract — donna

Canonical specification for runtime environments, I/O boundaries, backgrounded browser/computer automation, and subagent delegation. For operational workflow and approval gates see [`../AGENTS.md`](../AGENTS.md); for state hygiene and commit rules see [`../CONTRIBUTING.md`](../CONTRIBUTING.md).

## 1. Modular `tools/` Layout & Strict I/O Contracts

| Component | Path | Purpose |
| --- | --- | --- |
| `pip` -> `uv` Shim | [`tools/bin/pip`](bin/pip) | Intercepts accidental bare `pip` calls, warns on `stderr`, blocks system-Python mutation, and routes valid subcommands to `uv pip`. |
| Read-Only Mail Pull | [`tools/mail_pull/`](mail_pull/pyproject.toml) | `uv`-managed Python >=3.11 normalizer ([`pull.py`](mail_pull/pull.py), [`config.example.json`](mail_pull/config.example.json)) for read-only IMAP and local `.eml` drops. |
| Zero-Click Takeout | [`tools/google_takeout/`](google_takeout/README.md) | `uv`-managed Playwright driver that attaches to the machine's managed Chrome over CDP (`--mode attach`, default), verifies the Google session, submits a My Activity → Gemini export, polls the Takeout downloads page, and validates the archive. `--mode profile` is the self-launched fallback. |
| Portable Delegation | [`tools/delegate/`](delegate/package.json) | `bun`-managed TypeScript runner ([`run.ts`](delegate/run.ts)) invoking bounded local `opencode` / `pi` subagents or `dry-run` delta envelopes. |
| Chat-Archive Memory Import | [`tools/chat_import/`](chat_import/README.md) | `uv`-managed Python >=3.11 CLI ([`takeout.py`](chat_import/chat_import/takeout.py), [`search.py`](chat_import/chat_import/search.py)) importing Google Takeout Gemini/Bard/AI Studio activity into Donna's Capy Drive memory store. |

### Directory Input/Output Boundaries

- **Inputs**: Configuration files under `tools/*/`, local `.eml` drops (e.g., `.tmp/eml_drop/`), read-only IMAP mailboxes, and reference schemas in [`../templates/`](../templates/turnover.md).
- **Outputs**:
  - `mail_pull` writes normalized Markdown + YAML frontmatter items **exclusively** to [`../inbox/`](../inbox/README.md) and stores deduplication cursors in `../.state/mail_pull_cursor.json`.
  - `delegate` writes structured JSON delta envelopes to `stdout` (or scratch files under `../.tmp/`).
  - `chat_import` writes conversation Markdown, `chats/_index.jsonl`, and its dedupe cursor **exclusively** to the memory root (`~/.capy/drive/captain-captain/memory` by default, `--out` to override) and never copies raw Takeout archives into the repository.
  - `google_takeout` writes archives **only** outside the repository (`~/.capy/work/takeout`, with stage state, auth-block records, and failure screenshots under `<out-dir>/.state/`), and writes a browser profile only in fallback mode (`~/.capy/work/google-profile`). Attach mode never writes the managed profile at `~/.capy/browser/profile`. The runner refuses repo-internal paths unless they are gitignored.
  - Raw ingestion scripts **never** write directly to [`../active/`](../active/turnover.md), [`../templates/`](../templates/turnover.md), `../briefs/`, or `../archive/`; distillation is governed by [`../AGENTS.md`](../AGENTS.md).
- **Git-Ignored Runtime & Secret Paths** (enforced by [`../.gitignore`](../.gitignore)):
  `.venv/`, `node_modules/`, `.state/`, `.tmp/`, `artifacts/`, `.secrets/`, `.env`, `.env.*` (except `.env.example`), `*.pem`, `*.key`, `*credentials*.json`, `*token*.json`, temporary screenshots/recordings (`*.png`, `*.mp4`), and personal chat data (`memory/`, `Takeout/`, `*.zip`, `*.tgz`).

## 2. Environment Audit & Install Reference

### Capy Cloud Workspace (Primary)

Capy cloud machines ship ready to run out of the box:
- `git` (`2.56.1`), `uv` (`0.13.4`), `bun` (`1.4.4`), and Python `3.12+` are preinstalled.
- Isolated cloud browser/desktop automation (`capy.browser` / `capy.computer`) and native Captain/Crew + Subagent orchestration (`thread.create` / `subagent.create`) are built into Capy, so `cua-driver`, `opencode`, and `pi` are not installed by default on cloud machines.

### Local or Paired-Device CLI Installation (Optional Portability)

When running `donna` directly on a local workstation or paired macOS/Linux machine, install any missing tool with:

| Tool | Local Install Command | OS Permissions / Notes |
| --- | --- | --- |
| `git` | `xcode-select --install` (macOS) or `sudo apt-get update && sudo apt-get install -y git` (Ubuntu/Debian) | Required for state versioning. |
| `uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | Required for all Python tools and `tools/bin/pip`. |
| `bun` | `curl -fsSL https://bun.sh/install \| bash` | Required for `tools/delegate/` and TypeScript scripts. |
| `cua-driver` | `uv tool install cua-driver` | **macOS**: Grant **Accessibility** and **Screen Recording** permissions to your terminal/runner app in *System Settings -> Privacy & Security*. |
| `opencode` | `bun add -g opencode-ai` (or `curl -fsSL https://opencode.ai/install \| bash`) | Optional CLI subagent runner behind `tools/delegate/run.ts`. |
| `pi` | `bun add -g @mariozechner/pi-coding-agent` | Optional CLI extraction/coding runner behind `tools/delegate/run.ts`. |

## 3. Runtime Standardization & `pip` -> `uv` Protection

- **Python = `uv` Only**: Execute all Python tools and tests via `uv run` (e.g., `uv run --project tools/mail_pull pytest` or `uv run python tools/mail_pull/pull.py ...`) and manage packages inside virtual environments with `uv pip`. Bare global `pip` is strictly prohibited.
- **TypeScript / JavaScript = `bun` Only**: Execute scripts and tests via `bun run` and `bun test`.
- **Activating the `pip` -> `uv` Shim**:
  Prepend `tools/bin` to `PATH` in local shells or task runners:
  ```bash
  export PATH="$PWD/tools/bin:$PATH"
  ```
  Any call to `pip` hits [`tools/bin/pip`](bin/pip), which logs a clear warning to `stderr`, blocks `--system` / `--break-system-packages` flags so global Python cannot be mutated, and forwards supported subcommands to `uv pip` (exiting non-zero with `uv` guidance if `uv` is missing or the subcommand is unsupported).

## 4. Read-Only Mail Ingestion (`tools/mail_pull/`)

[`tools/mail_pull/pull.py`](mail_pull/pull.py) ingests rental correspondence into [`../inbox/`](../inbox/README.md) with zero remote mutation:

- **Strict Read-Only Guarantee**: IMAP connections always open via `imap.select(folder, readonly=True)` and fetch with `BODY.PEEK[]`. A read-only guard explicitly blocks `store`, `copy`, `delete`, `expunge`, `append`, and mutating `UID` calls, and no SMTP/sending module exists.
- **Categories Classified**: `property_manager`, `tenant`, `contractor`, `utility`, `solar_wifi` (including solar monitoring & new Wi-Fi password handoff), and `small_claims` (early lease exits & court correspondence).
- **Commands**:
  ```bash
  # Dry-run or ingest local .eml exports
  uv run python tools/mail_pull/pull.py --local-dir .tmp/eml_drop --dry-run
  uv run python tools/mail_pull/pull.py --local-dir .tmp/eml_drop

  # Read-only IMAP pull (reads password from env var named in config, e.g. DONNA_IMAP_PASSWORD)
  uv run python tools/mail_pull/pull.py --imap --config .secrets/mail_pull.json --dry-run

  # Run unit tests
  uv run --project tools/mail_pull pytest
  ```

## 5. Chat-Archive Memory Ingestion (`tools/chat_import/`)

[`tools/chat_import/`](chat_import/README.md) converts Google Takeout AI activity into Donna's durable memory store. Its contract here is the boundary, not the detail:

- **Sources**: `My Activity/Gemini Apps|Bard|AI Studio/MyActivity.json` (variant A `details[]`, variant B `userInteractions[]` protobuf-JSON blobs) and the `MyActivity.html` fallback, from a `.zip`, `.tgz`/`.tar.gz`, or extracted directory. Other Takeout products (Search, Chrome) are ignored.
- **Destination**: the memory root, `~/.capy/drive/captain-captain/memory` by default (`--out` overrides), laid out as `chats/<source>/<YYYY-MM>/<conversation_id>.md`, `chats/_index.jsonl`, and the dedupe cursor in `.state/chat_import_index.json`. Memory `README.md` documents the canonical layout, including `cards/` and `search/` reserved for distillation.
- **Never committed**: raw archives and imported transcripts are personal data. They stay in Capy Drive; `memory/`, `Takeout/`, `*.zip`, and `*.tgz` are git-ignored as a backstop and the importer warns if `--out` points inside a checkout.
- **Commands**:
  ```bash
  uv run --project tools/chat_import python -m chat_import.takeout --zip <takeout.zip|.tgz> --dry-run
  uv run --project tools/chat_import python -m chat_import.takeout --zip <takeout.zip|.tgz>
  uv run --project tools/chat_import python -m chat_import.search --query "solar inverter"

  # Run unit tests (synthetic fixtures only)
  cd tools/chat_import && uv run --project . pytest -v
  ```

## 6. Backgrounded Computer & Browser Automation

1. **Deterministic Scripts First**: Always prefer `uv` or `bun` scripts, local file parsing, and structured exports over GUI automation.
2. **Isolated / Backgrounded Execution (Never Steal Focus)**:
   - **On Capy (Primary)**: Use Capy's isolated cloud browser (`capy.browser`) or cloud desktop (`capy.computer`) for property-management, utility, solar monitoring, or court portals lacking APIs. Because execution runs on an isolated cloud machine, it steals zero focus from the user's personal screen.
   - **On a Local Paired Machine (Optional)**: Use `cua-driver` targeting a dedicated background window/session so active desktop focus is never interrupted.
3. **Plain-Language Reporting & Ambiguity Stop**:
   - Report clearly which portal URL, application, or window was accessed and what facts, screenshots (saved under `.tmp/`), or unsent drafts were captured.
   - If login state, MFA, captcha, or form layout is ambiguous, **stop immediately** and ask rather than guessing or clicking blindly.
   - All external submissions, messages, payments, and legal filings remain gated on explicit user approval under [`../AGENTS.md`](../AGENTS.md).
4. **Zero-Click Google Takeout** ([`tools/google_takeout/`](google_takeout/README.md)):
   - Contract: **attach first**. The machine's managed Chrome (persistent profile at `~/.capy/browser/profile`, DevTools endpoint `--cdp-url` / `DONNA_CDP_URL`, default `http://127.0.0.1:61100`) holds the Google session; the pipeline connects with `connect_over_cdp`, reuses its default context, opens one tab per stage, and **never closes the browser** — only the tabs it opened. Stages `verify → export → fetch` share that browser, and `--resume` continues from `<out-dir>/.state/pipeline.json`.
   - `--mode profile` is the documented fallback: it launches its own Chrome on `--profile-dir` (`~/.capy/work/google-profile`) and closes it. On Capy cloud machines a separately launched Chrome dies with its shell, so this is second choice and needs a visible desktop.
   - The only human step is the Google sign-in on this VM (Google binds sessions to the machine's hardware key). Attach mode reports `ok` / `needs_human` with the signed-in email and never types a credential; a profile-mode challenge stops the run with one sentence, a screenshot, and a 24-hour auth block rather than a retry loop.
   - Fetch polls `takeout.google.com/settings/takeout/downloads` (Gmail is the fallback), then validates the archive before handing it to `tools/chat_import/`. Attach mode saves through `page.expect_download()` + `download.save_as()` because an attached context has no configurable download path.
   - Profiles, archives, credentials, and screenshots never enter Git; `uv run --project tools/google_takeout python -m google_takeout.run --stage status` is the one-screen health check and names the active mode.

## 7. Subagent & Crew Delegation

Keep context clean and invisible to the user by delegating heavy batch extraction while retaining synthesis in the primary coordinator:

- **Capy Native Orchestration (Primary)**:
  - **Coordinator / Synthesis**: Captain threads (`thread.create`) running `google/gemini-4-carbon` or `google/gemini-4-neon` own user dialogue, conflict resolution, active tracker synthesis, and approval requests.
  - **Bounded Extraction / Triage**: Spawn isolated subagents (`subagent.create`) running `deepseek/deepseek-v4.1-flash-ads` (Val's default crew and subagent delegation model) for high-volume `inbox/` parsing, lease/PDF fact extraction, or itemized receipt tabulation, returning concise Markdown/JSON deltas.
  - **Model Routing Rules**: Use `deepseek/deepseek-v4.1-flash-ads` for conversational crew and subagent work where ads render; switch to `deepseek/deepseek-v4.1-flash-1017` for unattended CLI/API/automation triggers where ads cannot render. `google/gemini-4-argon` and `particle/particle-1` remain available as alternatives for structured extraction and triage.
- **Portable CLI Runner ([`tools/delegate/run.ts`](delegate/run.ts))**:
  - For local CLI runs using `opencode` or `pi` (or verifying task envelopes via `dry-run`):
    ```bash
    bun run tools/delegate/run.ts --runner dry-run --role extractor --input inbox --prompt "Extract utility transfer dates and solar Wi-Fi items"
    bun run tools/delegate/run.ts --runner opencode --role extractor --input inbox --prompt "Summarize small-claims receipts into JSON ledger rows"
    bun test tools/delegate/run.test.ts
    ```
  - When `opencode` or `pi` is not installed on `PATH`, `run.ts` exits cleanly with structured JSON pointing to Capy's native `subagent.create` / `thread.create` workflow, the recommended `deepseek/deepseek-v4.1-flash-ads` (or `-1017` unattended) routing, and the exact local install command.
