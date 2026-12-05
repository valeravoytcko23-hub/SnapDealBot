# SnapDeal Platform Evolution Roadmap

**Target:** evolve SnapDeal into a reliable TON P2P escrow and NFT marketplace.
**Delivery model:** incremental changes on `feat/snapdeal-platform-evolution`; review and merge through pull requests. The `main` branch remains untouched by feature work.

## Product and engineering principles

- Preserve existing deal, wallet, ledger, dispute, and referral behavior unless a migration is explicitly reviewed.
- Treat blockchain broadcasts as irreversible external side effects. An ambiguous result must enter reconciliation, never blind retry.
- Make every financial state transition transactional, auditable, and idempotent.
- Keep custody and automated mainnet payouts disabled until operational, security, and reconciliation gates pass.
- Ship in small slices with tests, migration notes, rollback instructions, and observable outcomes.

## Workstreams and milestones

### 0. Baseline and delivery controls
- Record current branch, deployment topology, environment-variable inventory, database schema, test coverage, and existing financial state machines.
- Confirm repository CI is required for pull requests; add dependency/security scanning and coverage reporting.
- Establish branch protection and a release checklist. Do not change production Render settings in this phase.

**Exit criteria:** repeatable baseline checks; documented service map; no secrets committed.

### 1. Security and threat model
- Threat-model Telegram authentication, admin authorization, wallet custody, withdrawal approval, webhook/API abuse, and dispute resolution.
- Make Telegram init-data freshness configurable while preserving the current 24-hour default until client session behavior is verified.
- Add short-lived server sessions and revocation as a separate compatible migration; do not treat initData as a long-lived API session.
- Add rate limits, strict request validation, CORS review, secure headers, admin audit trail, and secret-rotation procedures.
- Verify that authorization is enforced server-side for every admin and user-owned resource.

**Exit criteria:** negative authorization tests, abuse-case tests, documented key handling, reviewed threat model.

### 2. Financial core and TON reliability
- Map all wallet and deal state transitions and reconcile wallet balances against immutable ledger entries.
- Add durable event cursors/checkpoints, bounded backfill, deduplication, and monitoring for TON event ingestion.
- Introduce an outbox/job state machine for payouts and withdrawals, with leases, attempt metadata, and explicit unknown/broadcast/reconciled states.
- Persist transaction intent before broadcast and transaction identifiers immediately after broadcast; ambiguous sends go to manual reconciliation.
- Add invariant checks for non-negative balances, single settlement, exact amount matching, and unique blockchain event processing.
- Add testnet end-to-end scenarios for deposits, deal payment, NFT delivery, seller payout, fee, refunds, and withdrawal.

**Exit criteria:** replay-safe event processing; tested crash recovery; ledger reconciliation; no automatic retry of ambiguous broadcasts.

### 3. Runtime architecture
- Separate HTTP API, Telegram bot polling/webhook, blockchain watcher, and financial job worker.
- Use explicit worker concurrency and database advisory locks/leases to prevent duplicate consumers.
- Add graceful shutdown, health/readiness endpoints, bounded HTTP clients, retry/backoff, and structured logs.
- Keep service extraction compatible with current Render deployment before changing production topology.

**Exit criteria:** each process can restart independently; only one logical owner processes each job; deployment/rollback runbooks exist.

### 4. Admin and operations console
- Add role-based permissions, immutable admin action log, review queues, transaction explorer links, and reconciliation tools.
- Add operational dashboard for deals, wallet liabilities, pending withdrawals, disputes, worker lag, failed jobs, and platform fees.
- Require explicit confirmation and reason codes for sensitive financial actions.

**Exit criteria:** every sensitive admin action is attributable and auditable; read-only monitoring is available.

### 5. Mini App UX and accessibility
- Audit every user journey: create/join deal, connect wallet, deposit NFT, pay, receive asset, dispute, refund, wallet deposit/withdrawal.
- Improve loading/empty/error states, transaction progress, fee transparency, mobile layouts, localization, and accessibility.
- Add frontend tests for critical flows and API contract tests.

**Exit criteria:** complete tested journeys on mobile Telegram clients; no misleading transaction-success UI.

### 6. NFT intelligence and risk
- Add collection verification provenance, ownership checks, metadata normalization, stale-data handling, and safe image handling.
- Add floor/market metrics only from documented data sources with timestamps and confidence labels.
- Flag suspicious price deviations and known risk signals as decision support, never as a guarantee of authenticity.

**Exit criteria:** every metric has a source and timestamp; risk flags are explainable; external API failure degrades safely.

### 7. Reputation and trust
- Derive reputation only from completed, non-reversed transactions and eligible feedback.
- Prevent self-reviews, duplicate reviews, retaliation abuse, and manipulation by linked accounts where feasible.
- Publish transparent rating rules and dispute impact.

**Exit criteria:** reproducible reputation calculations and abuse tests.

### 8. PRO/VIP and monetization
- Define subscription entitlements and server-side enforcement before UI promotion.
- Make discounts, referral rewards, fees, and expiry calculations deterministic and auditable.
- Add billing state reconciliation and idempotent entitlement updates.

**Exit criteria:** no client-trusted entitlements; financial terms are visible before confirmation.

### 9. Growth and ecosystem
- Improve referral attribution, onboarding, invite/deep links, lifecycle messaging, and partner reporting.
- Add cohort, funnel, retention, and revenue analytics with privacy-conscious aggregation.
- Validate growth experiments behind feature flags.

**Exit criteria:** metrics are attributable and experiments can be disabled without deploys.

### 10. Production and mainnet readiness
- Run load, chaos, restore, backup, dependency, and security tests.
- Verify key custody, hot-wallet limits, operational alerts, incident response, and manual recovery.
- Complete a mainnet readiness review; keep custody automation off until all sign-offs pass.

**Exit criteria:** signed release checklist, tested recovery, reconciled liabilities, and an approved operational runbook.

## Immediate implementation slice

1. Create a configurable Telegram init-data max age with the existing 86,400-second default.
2. Add tests for expired and future-dated signed init data.
3. Keep the existing authentication contract and response shape unchanged.
4. Add this roadmap as the shared implementation record.
5. Next: inventory all financial transitions and build replay/crash-recovery tests before changing payout execution.

## Explicit non-goals for the first slice

- No production deployment or Render environment changes.
- No enabling mainnet custody or payout automation.
- No database schema changes before a migration and rollback plan are reviewed.
- No changes to existing user balances or historical ledger rows.
