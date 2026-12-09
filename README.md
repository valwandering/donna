# donna
*"I'm not apologizing for what I am"*

Git-backed operational workspace for managing a small residential rental business through **Capy** (Captain + Crew). The owner interacts conversationally while durable checklists, active unit trackers, dispute records, and deterministic scripts stay organized and auditable in Git.

## What This Workspace Tracks

- **Unit Turnovers & Recurring Deadlines**: Move-out inspections, contractor prep, recurring **15th-of-the-month** operational checkpoints, and **move-in date** readiness.
- **How & Who Tenants Pay**: Designated payee account/entity, payment method or portal, rent due dates, grace periods, late-fee terms, and deposit handling.
- **Core Lease Elements**: Occupants, term dates, early-exit and mitigation clauses, maintenance thresholds, and required addenda.
- **Utility Fact Sheets**: Electric, gas, water/sewer, trash, and internet provider details, billing responsibility, transfer rules, and confirmation numbers.
- **Solar Company Coordination**: Inverter/monitoring continuity, net-metering alignment, and **sharing the new house/tenant Wi-Fi password with the solar company** at turnover so production telemetry stays online.
- **Reusable Templates vs. Active State**: General playbooks and master checklists live in [`templates/`](templates/turnover.md), cleanly separated from unit-, tenant-, and case-specific facts in [`active/`](active/turnover.md).
- **Early-Exit & Small-Claims Disputes**: Prior tenants vacating early, re-letting mitigation logs, itemized security deposit accounting deadlines, court preparation, evidence indexes, and generalizable lessons.

## Workspace Layout

| Path | Role |
| --- | --- |
| [`active/`](active/turnover.md) | Live operational state: [`active/turnover.md`](active/turnover.md) (current unit turnover) and [`active/disputes.md`](active/disputes.md) (active early-exit & small-claims cases). |
| [`templates/`](templates/turnover.md) | Reusable master schemas and playbooks: [`templates/turnover.md`](templates/turnover.md) and [`templates/dispute-lessons.md`](templates/dispute-lessons.md). |
| [`inbox/`](inbox/README.md) | Staging drop for normalized mail items, local `.eml` exports, PDFs, and raw notes awaiting distillation (see [`inbox/README.md`](inbox/README.md)). |
| [`briefs/`](briefs/.gitkeep) | Dated concise operational briefs (`briefs/YYYY-MM-DD.md`) summarizing upcoming deadlines and decisions. |
| [`archive/`](archive/.gitkeep) | Completed turnovers, closed disputes, and superseded briefs retired out of `active/`. |
| [`tools/`](tools/README.md) | Modular `uv` (Python) and `bun` (TypeScript) utilities: `pip` -> `uv` shim, read-only `mail_pull`, portable `delegate` runner, and the `chat_import` Google Takeout memory importer. |

## Canonical Control Files (DRY & Pointer-First)

Each operational rule has **one canonical home**; every other file links to it rather than repeating instructions:

- [`AGENTS.md`](AGENTS.md) — Conversational operating rules for Capy (Captain + Crew), delta-first state updates, action buckets, missing-field/conflict audits, and mandatory user approval gates.
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Repository hygiene, anti-bloat state discipline (no raw transcripts or run logs in state Markdown), deduplication/archiving, and Git commit cadence.
- [`tools/README.md`](tools/README.md) — Tooling I/O contracts, `uv`/`bun` runtime standard, `pip` -> `uv` shim, read-only mail ingestion, backgrounded cloud/local computer & browser automation, and Capy native + CLI subagent delegation.
- [`LICENSE`](LICENSE) — GNU General Public License v3.0 (GPLv3).
