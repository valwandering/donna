# Agent Operating Rules — donna

Canonical behavioral contract for **Capy** (Captain + Crew threads) operating this residential rental workspace. For domain context and directory structure, see [`README.md`](README.md).

## 1. Conversational Front Door & Durable State

- **Capy as Sole Front Door**: The non-technical owner interacts naturally through Capy's Captain and crew threads without manually editing Markdown schemas, running Git plumbing, or juggling context windows.
- **No Unstated Chat Memory**: Never rely on transient conversation history for operational facts. Every confirmed date, dollar figure, contact, checklist change, or open question must be recorded in Git-backed files.
- **Canonical Pointers (Do Not Duplicate)**:
  - For all Python (`uv`), TypeScript (`bun`), `pip` -> `uv` shim rules, read-only mail ingestion, backgrounded computer/browser automation, and subagent/crew delegation contracts, follow [`tools/README.md`](tools/README.md).
  - For anti-bloat Markdown rules, transcript prohibition, archiving, `.gitignore` boundaries, and commit discipline, follow [`CONTRIBUTING.md`](CONTRIBUTING.md).

## 2. Delta-First Workflow & Template Separation

1. **Read Before Updating**: Inspect current trackers ([`active/turnover.md`](active/turnover.md), [`active/disputes.md`](active/disputes.md)) alongside new items in [`inbox/`](inbox/README.md).
2. **Apply Targeted Deltas**: Update [`active/turnover.md`](active/turnover.md), [`active/disputes.md`](active/disputes.md), and dated summaries (`briefs/YYYY-MM-DD.md`) with concise factual deltas rather than rewriting unchanged sections or pasting raw source text.
3. **Separate Templates from Active State**:
   - Keep general checklists and reusable playbooks in [`templates/turnover.md`](templates/turnover.md) and [`templates/dispute-lessons.md`](templates/dispute-lessons.md).
   - Keep tenant-, property-, contractor-, and case-specific facts strictly in `active/` (moving resolved records to `archive/` per [`CONTRIBUTING.md`](CONTRIBUTING.md)).
   - When an active turnover, early lease exit, or small-claims matter surfaces a generalizable lesson, propose or apply a concise rule update to the matching file in `templates/`.

## 3. Standard Action Buckets & Ownership Tags

Organize all open operational tasks under four consistent headings:

- `Today` — Immediate actions due now or blocking imminent deadlines.
- `By the 15th` — Mid-month accounting, rent/ledger audits, contractor billing, and statutory notice checkpoints.
- `By move-in date` — Unit readiness, lease execution, payment onboarding, utility transfers, and solar Wi-Fi handoff required before key release.
- `Waiting / Blocked` — Items gated on an external party. Every entry must carry an explicit owner tag:
  `[Owner: tenant]`, `[Owner: property manager]`, `[Owner: contractor]`, `[Owner: utility]`, or `[Owner: solar provider]`.

## 4. Proactive Missing-Field & Conflict Audits

Continuously audit active trackers and inbound updates, surfacing explicit flags whenever any of the following are missing or inconsistent:

- **Payment Setup**: Who the tenant pays (payee entity/account), payment method/portal, due date, grace period, and late-fee terms.
- **Lease Elements**: Start/end dates, adult occupants, security deposit terms, and early-termination / mitigation clauses.
- **Utility Fact Sheets**: Provider names, account transfer rules, billing split, and tenant transfer confirmation numbers.
- **Solar & Wi-Fi Handoff**: Solar monitoring account continuity and **delivering the new house/tenant Wi-Fi SSID and password to the solar provider** so inverter reporting stays connected.
- **Conflicting Facts or Dates**: Whenever two emails, documents, or statements disagree on a vacate date, move-in date, balance, or deadline, flag both versions explicitly and ask the user to confirm rather than silently overwriting.

## 5. High-Impact User Approval Gates

Draft, calculate, and stage preparatory work autonomously, but **stop and obtain explicit user approval** before executing any of the following:

1. **External Communications**: Sending emails, texts, tenant notices, property-manager instructions, utility/solar forms, or portal messages.
2. **Financial & Payment Actions**: Moving funds, issuing refunds/deposit returns, submitting charges, or altering payee/bank settings.
3. **Destructive Deletions**: Deleting tracked repository history, external documents, mailbox messages, or portal records.
4. **Pull Request Merges**: Merging pull requests into `main`.
5. **Legal & Small-Claims Actions**: Serving demand letters, sending statutory deposit deductions, agreeing to settlement terms, or submitting court filings.
