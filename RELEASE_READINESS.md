# SnapDeal 2.0 release readiness

## Current decision

**Do not treat this branch as production-ready or enable Mainnet custody/payouts.** The free-tier variant keeps Telegram polling and a read-only TON watcher in the single Render web process, while deliberately keeping the signing mnemonic out of that process. This avoids a paid Render Worker but sacrifices guaranteed uptime and automatic payouts.

## Verified in the repository

- The free-tier web process starts Telegram polling and the read-only TON watcher in the same single instance; a scheduled GitHub Actions health ping attempts to keep Render awake but does not guarantee uptime.
- The web process no longer initializes the TON signing wallet; `ESCROW_MNEMONIC` is worker-only and the API reads the public `ESCROW_ADDRESS`.
- TON wallet binding now requires a short-lived, single-use TON Connect proof with Ed25519 signature, domain and timestamp verification; deal creation/join rejects unverified wallet addresses.
- The isolated worker entrypoint remains available for paid/VPS deployments that require signing and automated payouts; it is not provisioned by the free-tier Render Blueprint.
- TON network defaults to Testnet; custody and payout automation default to disabled on Testnet and Mainnet, and workers require explicit opt-in before broadcasting.
- Low-level account transactions are durably ingested into an evidence inbox with transaction hash / logical-time idempotency; only finalized and exactly matched evidence can advance deal state.
- Native TON candidate decoding supports the documented TonAPI transaction `type` field and text-comment `msg_data` representation, while requiring explicit successful/non-aborted transaction state, an internal unbounced message, exact destination, zero opcode, decoded text, positive nanotons amount, LT, and transaction hash. Regression fixtures cover this response shape; real Testnet payload validation remains outstanding.
- Native TON and TEP-62 NFT ownership notifications are decoded as candidates; wallet deposits and deal transitions are applied only after their separate database checks.
- Trace validation follows TonAPI's documented structural finality conditions and rejects missing fields, emulation, failed transactions, and unresolved internal messages.
- Current NFT owner is checked independently.
- Candidate-to-deal matching requires exact deal code, buyer, recipient, nanotons amount, NFT item, seller, trace finality, and escrow ownership evidence.
- The read-only watcher applies verified NFT-deposit and exact buyer-payment transitions from the low-level inbox, and processes finalized wallet deposit intents with the existing idempotent ledger.

## Production blockers

1. **Free-tier availability is best-effort only.** Render Free can sleep, and GitHub Actions scheduled keepalive runs are not guaranteed to execute on time. Telegram polling and TON monitoring can therefore be delayed. Do not rely on this arrangement for time-critical settlement or custody operations.
2. **No production migration rehearsal.** The new inbox / checkpoint columns and tables are added idempotently through `schema.sql`, but have not been exercised against a disposable PostgreSQL instance or a copy of the production schema.
3. **No live Testnet integration evidence.** Unit tests mock TONAPI responses. Before any financial transition is enabled, capture and validate real Testnet transaction, trace, NFT ownership, and pagination payloads, including provider errors and delayed indexing.
4. **Settlement and payout reconciliation are incremental, not fully proven.** Finalized evidence can advance deal state and queue payouts, but the live Testnet lifecycle and interrupted-broadcast recovery still require end-to-end verification.
5. **Payouts are sequential, not an atomic blockchain transaction.** NFT, seller TON, and fee transfers can partially succeed. Hashes are persisted per completed send and uncertain outcomes are quarantined for manual reconciliation; independent on-chain verification of every payout leg remains a release gate.
6. **Mainnet is not approved.** Wallet custody, payout automation, secrets, fee wallet, operational monitoring, incident response, and an independent smart-contract / transaction-flow review remain release gates.

## Required gates before merging to the production-connected `main`

- If automatic custody or payouts are required, provision an isolated, always-on signing worker on a paid host and verify API/worker health independently. The free-tier web process must remain read-only.
- Run database migration tests against PostgreSQL and confirm startup is backward-compatible.
- Validate the TONAPI response schemas and pagination behavior with real Testnet fixtures.
- Complete an end-to-end Testnet deal lifecycle with two independent wallets and NFT ownership checks.
- Complete live Testnet tests for idempotent deal transitions, all payout legs, partial failure, and manual reconciliation.
- Confirm Render service configuration, environment variables, health checks, rollback procedure, and alerting.
- Obtain an independent security review before enabling custody or Mainnet payouts.

Until these gates pass, keep this branch separate from `main`. A green unit-test workflow is necessary but is not a production security audit.


## TON Connect proof rollout gate

The API issues a random five-minute challenge tied to the authenticated Telegram user. The Mini App requests `ton_proof` during the wallet connection, submits the signed proof, and the API checks the exact configured domain, timestamp, challenge, on-chain public key and Ed25519 signature before saving the wallet. A challenge is consumed atomically and cannot be replayed. Before enabling production wallet onboarding, validate the TonAPI account `public_key` response and complete real Testnet connect/disconnect/reconnect tests with supported wallet apps. A dedicated `users.wallet_verified` flag defaults to false, so existing wallet addresses stored before this change are not retroactively trusted; affected users must reconnect and prove ownership. Wallet withdrawals are restricted to the currently verified address.


## Settlement and refund worker (incremental implementation)

- Finalized low-level TON inbox candidates are matched against the deal code, exact nanotons amount, registered buyer/seller wallet, NFT address and escrow account before the database state can advance.
- NFT deposit and native TON payment evidence are applied in a single PostgreSQL transaction with transaction-hash idempotency.
- Chain payouts require explicit custody and payout opt-in on every network. The worker confirms the NFT is owned by the buyer before sending seller/fee TON, then independently scans each recipient's low-level transaction history for the exact sender, amount, and deal comment and checks the corresponding trace before finalizing. Each broadcast hash is persisted immediately; unresolved or interrupted sends are quarantined to manual review rather than blindly retried.
- Seller NFT refunds are queued by the API and broadcast only by the isolated worker. The worker checks escrow ownership before sending and checks seller ownership afterward. Uncertain outcomes go to manual review.
- A dispute can pause a chain payout while it is still pending. A chain refund selected by an admin is deliberately left in manual review; the service does not pretend an off-chain ledger credit can reverse an irreversible on-chain payment.

- Case-sensitive Base64 TON transaction hashes are preserved across inbox storage, trace evidence, matching, settlement, and checkpoints. Schema bootstrap includes a collision-safe repair of historical inbox hashes from retained raw transaction JSON.
- Interrupted refund and internal-wallet NFT payout jobs are quarantined to manual review after a stale timeout; restart recovery never resets an ambiguous broadcast to a retryable state.

These are incremental application-level safeguards, not a substitute for live Testnet trace fixtures, PostgreSQL migration rehearsal, on-chain reconciliation testing, independent security review, and custody/legal review. Mainnet payouts remain disabled by default.


## Incremental payout receipt verification

- Seller and fee transfers are no longer treated as complete merely because the wallet SDK returned a submission hash.
- The worker polls each destination account's low-level TON transaction history and requires an inbound transfer from the escrow wallet with the exact nanotons amount and deal-specific comment.
- The matching transaction trace must contain successful, non-aborted transactions. Internal messages are considered resolved only when a child transaction carries the corresponding inbound message hash; bounced or unmatched internal messages keep the trace pending.
- A timeout or unresolved trace leaves the deal in manual review with already-submitted transaction hashes retained. No automatic resend is attempted.
- Real Testnet fixtures must confirm the TONAPI field mapping and trace-child hash representation before enabling automated custody.

## NFT receipt gate (additional release blocker)

Before any production custody review, prove on Testnet that all NFT payout and refund paths require a recipient-side TEP-62 ownership notification, exact item/previous-owner/recipient matching, a finalized trace, and current-owner confirmation. Manual admin recovery must discover and verify evidence independently rather than trusting a supplied hash. Missing or ambiguous evidence must remain in manual review. Automated payouts and Mainnet custody remain disabled until supervised Testnet E2E and independent security review are complete.

## Recovery implementation status

Finance-admin reconciliation for quarantined chain payouts and NFT refunds is implemented. The endpoints independently discover recipient-side receipts and require complete verification before settlement; no endpoint accepts an operator-supplied hash as proof. Recipient receipt hashes are stored separately from sender submission hashes. Remaining release blockers are supervised independent-wallet Testnet E2E (including restarts, partial failures, duplicate/replay and provider outages), dedicated always-on signing worker operations, and independent security review. Mainnet custody and automated payouts stay disabled.
- Manual withdrawal recovery also verifies recipient-side TON evidence (exact amount, destination, escrow sender, operation comment, finalized trace); sender and recipient hashes are retained separately. High-value withdrawals still require two distinct admins.
- A read-only Testnet preflight script is available at `scripts/testnet_readonly_preflight.py`. It validates Testnet TONAPI account reachability, optional seller/buyer/NFT ownership, and PostgreSQL schema presence without signing or writing; it rejects an API environment containing `ESCROW_MNEMONIC` or enabled payout flags. A pass is infrastructure readiness only, not approval for a payout rehearsal.


## PR #15 — safe verification update (2026-12-06)

### Automated verification on branch head

The code-and-test commit `fb7acda74e38890a236c2c2f380b1165d899cc51` passed the full verification set. The subsequent documentation-only head `c2a5f94c6432059168d8c2c8d00174bfa12c17e9` also passed fresh CI and SnapDeal checks:

- GitHub Actions CI (push and pull-request runs): Python compilation, Pyflakes across `app`, `scripts`, and `tests`; frontend JavaScript syntax; payout dry-run simulations; unit tests; PostgreSQL schema bootstrap; and repeat-application/hash-repair checks.
- SnapDeal checks: **196 unit tests passed**, Pyflakes, and frontend JavaScript syntax.
- PostgreSQL 16 CI: fresh schema bootstrap passed; seeded historical case-folded Base64 TON transaction hashes were repaired to their exact case; the second schema application passed.

Run records:
- CI push: https://github.com/valeravoytcko23-hub/SnapDealBot/actions/runs/47694613413
- CI pull request: https://github.com/valeravoytcko23-hub/SnapDealBot/actions/runs/47694617847
- SnapDeal checks: https://github.com/valeravoytcko23-hub/SnapDealBot/actions/runs/47694617942
- Latest documentation-head CI (pull request): https://github.com/valeravoytcko23-hub/SnapDealBot/actions/runs/47694695890
- Latest documentation-head SnapDeal checks: https://github.com/valeravoytcko23-hub/SnapDealBot/actions/runs/47694695932

### Additional deterministic fault-injection coverage

Added `tests/test_pr15_fault_injection.py` to exercise:

- duplicate processed events do not reapply NFT actions;
- in-progress events do not advance their checkpoint;
- a PostgreSQL failure while persisting a low-level transaction prevents cursor advancement;
- TONAPI low-level native transfer fixtures reject failed, aborted, bounced, external, and wrong-recipient messages;
- TEP-62 ownership-notification fixtures require the expected opcode and previous owner;
- traces with failed transactions, bounced messages, or unresolved internal messages remain unfinalized;
- high-value withdrawal approval requires two distinct administrators; replaying the first administrator's approval does not count twice.

All tests use in-memory fakes or inert JSON fixtures. They do not load a signer, contact a wallet, broadcast a message, or mutate a live database.

### TONAPI format review and boundary

The decoder fixture follows TONAPI's documented low-level transaction/message representation (`type`, `raw`, `in_msg`, `msg_data` text payload). TONAPI's own Events documentation warns that high-level event/action structures can change and should not be used as the source of business logic; the PR's settlement path therefore relies on low-level transaction evidence and finalized traces instead.

References:
- https://docs.tonconsole.com/tonapi/rest-api/blockchain
- https://docs.tonapi.io/tonapi/rest-api/events
- https://docs.tonapi.io/academy/transaction-tracking

**Not yet verified:** no live read-only request was made against the project's configured TON Testnet escrow, seller, buyer, or NFT addresses during this pass. The fixture tests validate documented payload shapes, not a captured SnapDeal Testnet transaction. The read-only preflight still needs to be run with explicitly supplied public Testnet addresses and the isolated API environment. No secret values were read to perform this review.

### Release blockers remain unchanged

1. Capture real Testnet low-level transaction, TEP-62 ownership notification, and trace payloads for the project's own independent wallets; verify field mapping and pagination boundaries.
2. Complete supervised two-wallet Testnet lifecycle and negative cases: duplicate delivery, provider outage, worker restart, partial send, delayed/unresolved receipt, manual recovery, and no-resend behavior.
3. Rehearse migrations against a disposable copy matching the production PostgreSQL version and data shape; verify ledger reconciliation.
4. Confirm the API runtime has no signing mnemonic configured. Render currently lists an `ESCROW_MNEMONIC` variable name; its value was not read, so whether it is populated is unverified.
5. Provision and independently validate an always-on isolated worker only after separate approval and budget; this task did not create paid infrastructure.
6. Obtain independent security and operational review before any custody or Mainnet decision.

Keep `TON_NETWORK=testnet`, `WALLET_CUSTODY_ENABLED=false`, and `PAYOUT_AUTOMATION_ENABLED=false`. This verification does not authorize a merge, deployment, signing, or transfer.


### Follow-up audit: receipt/submission hash separation (2026-12-06)

A further code review found that manual reconciliation could copy a recipient-side receipt hash into the sender-submission hash column when the original submission hash was missing. This conflated two different chain observations and could make later incident reconstruction ambiguous.

Corrected on the PR branch:
- chain payout manual reconciliation now writes only the three recipient receipt columns;
- internal-wallet NFT manual reconciliation writes only the NFT receipt column;
- manual withdrawal reconciliation writes only `payout_receipt_tx`, preserving any previously recorded `payout_tx`;
- regression assertions now reject SQL updates that write a recipient receipt into a sender-submission column.

The latest PR head is `65e49f59e5f2e97044a9e8a0743e72a14de5c7b3`. SnapDeal checks passed, including all 196 unit tests and Pyflakes. The latest pull-request CI has passed Python compilation, Pyflakes, frontend syntax, payout dry-run simulations, unit tests, and PostgreSQL schema/hash-repair steps.

This remains a code-level verification only. The following are still required before merging the draft PR: project-specific read-only Testnet evidence, independent security review, and operational sign-off. No wallet, database, Render, deployment, or chain action was performed.


### Address-free live TON Testnet API smoke (2026-12-07)

Added `scripts/ton_testnet_public_smoke.py` and the `ton-testnet-readonly-smoke` GitHub Actions job. It makes a single read-only GET to the official TONAPI Testnet endpoint using the public sample account from TON's documentation, then validates the live low-level transaction response shape consumed by the application decoder. No project addresses, API key, database, wallet, signer, or secret is needed; no transaction can be sent by this script.

This removes the project-address dependency for the **API-format compatibility check**. It does not replace project-specific Testnet E2E evidence: escrow/payment matching, seller/buyer/NFT ownership, recipient payout receipts, and worker restart recovery remain unverified until real public project Testnet addresses and a disposable database are available.
