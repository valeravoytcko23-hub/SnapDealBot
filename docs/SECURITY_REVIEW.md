# SnapDeal Security and Reliability Review

**Scope reviewed:** current `main` snapshot represented by the platform-evolution branch base, with focused review of `app/security.py`, `app/config.py`, `app/ton_service.py`, `app/worker.py`, `app/database.py`, `app/wallet_service.py`, `app/main.py`, and the existing CI workflow.

This is a code-level review, not a penetration test, financial audit, or confirmation of live production configuration.

## Findings

### Critical priority — blockchain event interpretation is a financial trust boundary

`app/worker.py` makes deposit-credit and deal-payment decisions from TonAPI high-level `actions` (for example `TonTransfer` and `NftItemTransfer`). TonAPI's own account/events documentation says these actions are intended for display and advises against building application logic on them because their structure can change.

**Risk:** a provider interpretation/schema change can affect whether deposits are credited or deals are marked paid.

**Required remediation:**
- Verify the underlying on-chain transaction/message and contract-level transfer semantics independently of the presentation-oriented action model.
- Validate sender, recipient, asset address, amount in nanotons, comment/payload, transaction success, and finality/confirmation policy from canonical transaction data.
- Keep provider event parsing as a discovery mechanism only; never treat an unverified high-level action as sole proof of payment.
- Add adversarial fixtures for malformed, incomplete, duplicated, reordered, and provider-version-changed events.

### Critical priority — event ingestion has no durable pagination checkpoint

`TonService.fetch_escrow_events()` requests a fixed latest-events window (100) and `process_blockchain_events()` polls it repeatedly. There is no persisted logical-time cursor or bounded historical backfill loop in the reviewed code.

**Risk:** if the service is offline long enough for more than the returned window to pass, older deposits can fall outside the fetched page and remain undiscovered.

**Required remediation:**
- Persist a checkpoint for the last fully reconciled account transaction/logical time.
- Fetch older pages using the documented account-events pagination parameters and process them in order.
- Advance the checkpoint only after every relevant transaction in the page has been durably recorded.
- Add overlap/replay protection and periodic reconciliation against canonical account transaction history.
- Alert on checkpoint lag and unusually large gaps.

### High priority — chain payout completion has a weak final-state predicate

`Database.complete_deal_payouts()` currently changes a chain-paid deal to completed when the row is `status='paid'`; it does not require the payout state to be the expected final intermediate state or require the previously persisted step hashes to match the supplied hashes.

**Risk:** an accidental or future incorrect caller could finalize a paid deal without proving that all payout steps were persisted.

**Required remediation:**
- Restrict finalization to the exact allowed payout state and payment source.
- Require all mandatory step hashes to exist and match the supplied values; explicitly model fee skipped only when fee is zero.
- Use a transaction and return a clear conflict when invariants are not met.
- Add tests for missing NFT hash, missing seller hash, wrong fee state, duplicate completion, and concurrent completion.

### High priority — one web process owns unrelated long-running workers

`app/main.py` starts the blockchain watcher and Telegram polling inside FastAPI lifespan.

**Risk:** multiple web replicas can start duplicate watchers/pollers; deployments and web restarts couple API availability to worker lifecycle.

**Required remediation:**
- Separate API, Telegram bot, blockchain watcher, and payout worker process roles.
- Use database leases/advisory locks so accidental duplicate worker instances cannot claim the same logical job.
- Add graceful task cancellation and await task shutdown before closing the database pool.
- Keep the existing deployment topology until a tested migration plan is ready.

### High priority — health endpoint is liveness-only but reports no dependency readiness

`/health` returns `status=ok` without checking database connectivity, worker freshness, or blockchain provider availability.

**Risk:** the platform can be reported healthy while deal creation or deposit processing is unavailable.

**Required remediation:**
- Keep a cheap liveness endpoint.
- Add a readiness endpoint that checks DB connectivity and critical configuration.
- Expose worker heartbeat/checkpoint lag as metrics, without leaking secrets or wallet mnemonic data.
- Avoid making a temporary TON provider outage restart the API process.

### Medium priority — Telegram init-data freshness is hard-coded

The current verifier validates HMAC and rejects future timestamps, with a fixed one-day age window.

**Change started in this branch:** freshness is now controlled by `TELEGRAM_INIT_DATA_MAX_AGE_SECONDS`, retaining 86,400 seconds by default to avoid silently breaking current clients. Tests cover expired, future-dated, overridden, and invalid configuration cases.

**Next remediation:** measure actual Mini App request/session behavior, then introduce revocable short-lived server sessions with a migration path. Do not shorten the current default until client refresh behavior is verified.

## Existing controls worth preserving

- HMAC signature validation uses constant-time comparison.
- Duplicate init-data query fields are rejected.
- Financial amounts use `Decimal`.
- Wallet balance updates are generally wrapped in database transactions and row locks.
- Deposit intents use row locks and idempotency keys.
- Mainnet custody and payout automation default to disabled.
- Ambiguous payout errors are routed to manual review rather than blindly retried.

## Recommended implementation order

1. Build canonical TON transaction verification and a fixture suite.
2. Add durable event cursor/backfill and reconciliation.
3. Tighten chain payout finalization predicates and test all payout-state transitions.
4. Add worker leases/heartbeats and split runtime roles.
5. Add operational readiness, alerting, and admin audit events.
6. Implement revocable API sessions and rate limiting.
7. Only then consider mainnet custody automation after independent review and a testnet-to-mainnet release gate.

## References

- TonAPI Accounts API: https://docs.tonconsole.com/tonapi/rest-api/accounts/
- TonAPI Events API: https://docs.tonconsole.com/tonapi/rest-api/events/
- Telegram Mini Apps init-data validation: https://core.telegram.org/bots/webapps



## Remediation status (2026-12-05)

- Chain payout finalization now requires the ordered persisted NFT, seller TON, and fee steps, and the final transaction references must match the database. Ambiguous or incomplete execution remains in manual review.
- Mainnet chain-event state transitions are fail-closed by default through `MAINNET_CHAIN_EVENT_PROCESSING_ENABLED=false`. Do not enable this switch until raw canonical transaction/message verification replaces TonAPI presentation actions.
- TonAPI event pagination support accepts a `before_lt` cursor, but durable catch-up/backfill and canonical transaction verification are not complete. High-level event actions remain unsuitable as the source of truth for payments.
- PostgreSQL advisory locks now prevent multiple API replicas from concurrently running the blockchain watcher or Telegram poller.
- `/health` now checks database connectivity before reporting readiness.
- A separate Telegram-authenticated `/admin` page and protected, bounded user/deal/audit read APIs are available. Admin financial actions append audit records.
- Render Blueprint commission defaults are aligned to the approved 0.5 TON minimum and the 300 TON / 7% upper tier.
- CI checks application compile, pyflakes, both frontend JavaScript entry points, and unit tests.

### Remaining release blockers

1. Implement and independently test canonical TON transaction/message verification for incoming TON transfers and NFT transfers. Do not rely on TonAPI `actions` for financial state.
2. Implement durable logical-time catch-up/backfill with replay-safe event processing and reconciliation; the current `before_lt` page support alone is not a completed cursor.
3. Add integration tests against PostgreSQL for payout transitions, disputes, ledger invariants, and admin audit behavior.
4. Implement least-privilege admin roles and the remaining user-management, broadcasts, PRO/VIP, referrals, and risk workflows.
5. Complete testnet end-to-end testing and operational monitoring before any Mainnet custody or payout enablement.
