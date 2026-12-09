# Active Disputes & Small-Claims Tracker

Live case tracker for prior tenants vacating early, security deposit accounting, and small-claims court preparation. Reusable playbook and exhibit checklist live in [`../templates/dispute-lessons.md`](../templates/dispute-lessons.md).

> **Approval Gate**: Never send external notices, settlement offers, deposit deduction statements, or court filings without explicit user approval under [`../AGENTS.md`](../AGENTS.md). Keep entries factual and transcript-free per [`../CONTRIBUTING.md`](../CONTRIBUTING.md).

## Case Summary

| Field | Current Value |
| --- | --- |
| **Matter / Property** | Early Lease Exit & Small-Claims Recovery — `[MISSING — confirm unit identifier]` |
| **Prior Tenant(s)** | `[MISSING — confirm full legal name(s) on executed lease]` |
| **Lease Term End vs. Early Exit Date** | Scheduled lease end: `[MISSING]` · Actual vacate / key surrender: `[MISSING]` |
| **Forwarding / Service Address** | `[MISSING — confirm forwarding address for statutory notice & court service]` |
| **Mitigation / Re-Letting Cutoff** | Listing live date: `[MISSING]` · Replacement rent start date: `[MISSING — sync with active/turnover.md]` |
| **Court Venue & Case Number** | Venue: `[MISSING]` · Case `#`: `Not yet filed (gated on user approval)` |

## Key Dates & Statutory Deadlines

| Milestone | Date / Deadline | Status |
| --- | --- | --- |
| Written early-exit notice received | `[MISSING]` | Needs confirmation from `inbox/` or lease file |
| Possession / keys surrendered | `[MISSING]` | Anchors deposit accounting clock |
| Statutory itemized deposit statement due | `[MISSING — calculate from surrender date]` | High priority; draft requires user approval |
| Pre-filing written demand letter | `[MISSING]` | Stage after ledger & invoices finalize |
| Small-claims filing & service deadline | `[MISSING]` | Pending demand window & user approval |
| Small-claims hearing date | `TBD` | Not scheduled |

## Itemized Claim & Offset Ledger

| Line Item | Period / Reference | Amount (USD) | Documentation Status |
| --- | --- | --- | --- |
| Unpaid rent prior to vacate | `[MISSING]` | `$TBD` | Verify against payment ledger |
| Post-vacate rent subject to mitigation (capped at replacement rent start) | `[MISSING]` | `$TBD` | Requires listing proof + new lease start date |
| Cleaning / repairs beyond ordinary wear & tear | `[MISSING]` | `$TBD` | Requires dated contractor invoices |
| Lease-authorized late / early-exit / court costs (if applicable) | `[MISSING]` | `$TBD` | Verify lease clause & court fee schedule |
| **Less**: Security deposit held | Lease deposit | `($TBD)` | Verify original cleared deposit amount |
| **Less**: Partial payments / credits received | Ledger credits | `($TBD)` | Verify payment history |
| **Net Claim Balance** | — | **`$TBD`** | Reconcile before drafting demand |

## Evidence Index

| Exhibit | Description | Status / Location |
| --- | --- | --- |
| **Exhibit A** | Executed lease & addenda (term, rent, deposit, early-exit terms) | `[MISSING — locate signed PDF]` |
| **Exhibit B** | Move-in baseline checklist/photos vs. move-out checklist/photos | `[MISSING — collect from PM / files]` |
| **Exhibit C** | Full chronological rent & deposit payment ledger | `[MISSING — reconcile through vacate date]` |
| **Exhibit D** | Itemized contractor repair & cleaning invoices/receipts | `[MISSING — awaiting final invoices]` |
| **Exhibit E** | Mitigation log (listing date, showings, replacement rent start date) | `[MISSING — sync with active/turnover.md]` |
| **Exhibit F** | Written early-exit notice, itemized deposit statement & delivery proof | `[MISSING — index dates & tracking numbers]` |

## Open Questions

1. What exact date were keys/possession surrendered, and what is the jurisdiction's statutory day-count for itemized deposit accounting?
2. Did the prior tenant provide a verified forwarding address for certified deposit notice and small-claims service of process?
3. What is the confirmed rent commencement date for the incoming replacement tenant in [`turnover.md`](turnover.md) to cap post-vacate rent damages?
4. Are all deductible repair items backed by paid third-party invoices rather than unitemized estimates?

## Action Buckets

### Today
- [ ] Confirm prior tenant legal names, exact possession-surrender date, deposit held, and statutory deposit-accounting deadline.
- [ ] Pull and classify related correspondence via `tools/mail_pull/` into [`../inbox/`](../inbox/README.md) (see [`../tools/README.md`](../tools/README.md)) to populate missing dates and balances.

### By the 15th
- [ ] Reconcile the Itemized Claim & Offset Ledger against bank/portal records and contractor invoices.
- [ ] Draft (do **not** send without user approval) the itemized deposit accounting / pre-filing demand packet once figures are confirmed.

### By move-in date
- [ ] Lock the exact mitigation cutoff date once the incoming tenant's lease start date in [`turnover.md`](turnover.md) is finalized.

### Waiting / Blocked
- [ ] Forwarding address confirmation and response to balance/surrender walkthrough — `[Owner: tenant]`
- [ ] Move-in/move-out photo sets, full payment ledger export, and dated re-letting/showing log — `[Owner: property manager]`
- [ ] Final itemized repair/cleaning invoices separating tenant damage from routine turnover prep — `[Owner: contractor]`
- [ ] Final closing bill through vacate date for utility chargeback verification (if tenant-responsible) — `[Owner: utility]`
