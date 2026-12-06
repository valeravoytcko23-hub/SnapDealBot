# SnapDeal 3.0 — implementation and release gates

This document tracks the first hardening tranche. It is intentionally conservative: a green CI run does not authorize Mainnet custody, signing, or automatic payouts.

## Implemented on the isolated phase-1 branch

- PostgreSQL-backed readiness probe: `GET /health` returns 503 when the pool is unavailable or `SELECT 1` fails.
- Render Blueprint now declares `/health` as its health-check path.
- Public deal previews use an allowlist and do not expose participant IDs, participant wallet addresses, or internal payout/error fields. Participants retain their full deal-room response.
- Deal AI guidance reads the runtime commission, gas reserve, timeout, and payout gates; it does not claim that disabled payouts will happen automatically and does not present itself as an arbitrator.
- Admin audit writes and reads use the actual `admin_audit_log.details JSONB` schema. The old code attempted to write/read a non-existent `reason` column, which could turn an already-completed admin action into an HTTP 500 and break the audit view.
- Deal chat polling now defines the refreshed deal and participant status before rendering dispute messages. Previously the poller referenced undefined variables and silently swallowed the resulting error.
- Deal calculator no longer shows a stale hardcoded 0.2 TON fee; it displays the commission configured by the API, including VIP discount.
- Regression tests cover readiness, public deal privacy, AI policy/configuration, and audit schema compatibility.
- CI checks both frontend scripts and applies `schema.sql` twice to a fresh PostgreSQL 16 instance to test initial schema creation and idempotent bootstrap.

## Validation

- Python compilation and Pyflakes.
- JavaScript syntax checks for the Mini App and admin panel.
- Unit tests (112 passed on the commit before the PostgreSQL CI rehearsal was added; latest branch CI must be green before merge).
- PostgreSQL schema rehearsal is now part of CI and must pass on the final branch head.

## Still required before production use

1. Run the new PostgreSQL CI job successfully on the final branch head; rehearse the schema against a disposable copy of the actual database version/data shape before production rollout.
2. Run live Testnet integration tests with two independent wallets, real TONAPI transaction and trace payloads, NFT ownership changes, provider delays/errors, and pagination boundaries.
3. Exercise complete chain and internal-wallet deal lifecycles, including concurrent requests, repeated callbacks, worker restarts, partial broadcasts, manual reconciliation, refunds, and withdrawal approval flows.
4. Verify all financial ledger/account/platform balances against PostgreSQL and inspect unresolved deposits, withdrawals, payouts, and refunds before rollout.
5. Provision a continuously running dedicated worker before relying on time-sensitive Telegram polling, TON monitoring, custody, or payouts. The existing Render web service is on the Free plan and runs best-effort background tasks in its web process; a keepalive workflow is not an uptime guarantee.
6. Confirm the Render health check, environment variable names (never copy secret values into Git), backup/restore procedure, alerts, and rollback plan after merge.
7. Obtain an independent review of custody, signing, TON transfer flows, dispute/refund policy, and operational/legal responsibilities before Mainnet.
8. Keep `TON_NETWORK=testnet`, `WALLET_CUSTODY_ENABLED=false`, and `PAYOUT_AUTOMATION_ENABLED=false` until the above gates are explicitly signed off.

## Rollout boundary

- This branch and its pull request are isolated from `main`.
- No production Render deployment has been triggered by this work.
- Do not merge this PR as a substitute for live Testnet evidence or an independent security review.
- Mainnet custody and automatic payouts are not approved by this implementation tranche.
