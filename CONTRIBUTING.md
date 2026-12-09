# Repository Hygiene & Commit Discipline — donna

Canonical hygiene rules keeping `valwandering/donna` lean, scannable, and auditable. For domain overview see [`README.md`](README.md); for assistant workflow and approval gates see [`AGENTS.md`](AGENTS.md).

## 1. Anti-Bloat State Markdown Rules

- **No Raw Dumps in State Files**: Never paste full email threads, chat transcripts, raw HTML, verbose provenance headers, or CLI run logs into [`active/`](active/turnover.md), [`templates/`](templates/turnover.md), or `briefs/`.
- **Git Holds the History**: Rely on `git log` and `git diff` for chronological audit trails and rollback points. Do not maintain append-only changelogs or session diaries inside state Markdown files.
- **Distill Inbound Material**: When processing items from [`inbox/`](inbox/README.md), extract only concise facts, updated dates/amounts, checklist completions, and open questions into `active/` or `briefs/YYYY-MM-DD.md`.

## 2. Deduplication & Archiving

- **Single Entry per Task or Fact**: Update existing checklist lines and ledger rows in place instead of appending duplicate bullets.
- **Archive Completed or Superseded Records**: Once a unit turnover completes, a dispute settles/closes, or a brief is superseded, move the finished summary record to `archive/` (e.g., `archive/YYYY-MM-turnover-<unit>.md`) so `active/` reflects only live obligations.

## 3. Ignored Runtime, Cursor & Secret Paths

- Keep [`.gitignore`](.gitignore) synchronized with the runtime, cursor, scratch, and credential paths specified in [`tools/README.md`](tools/README.md) (`.venv/`, `node_modules/`, `.state/`, `.tmp/`, `artifacts/`, `.secrets/`, `.env*`, keys, and OAuth/IMAP tokens).
- Never commit secrets, passwords, live API tokens, or untracked runtime cursors. Reference environment variable names (such as `DONNA_IMAP_PASSWORD` in [`tools/mail_pull/config.example.json`](tools/mail_pull/config.example.json)) instead.

## 4. Git Commit Cadence

- Run `git status` and verify no runtime artifacts or secrets are staged before committing.
- Stage focused, cohesive changes and write clear imperative commit messages (`chore: ...`, `docs: ...`, `feat: ...`, `fix: ...`) after each meaningful operational delta or tooling update.
