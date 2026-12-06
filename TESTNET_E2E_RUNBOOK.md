# TON Testnet end-to-end release runbook

This runbook is for an isolated **TON Testnet** rehearsal only. It does not authorize Mainnet custody or payouts. The chain worker can automatically execute a chain-paid deal on Testnet only when both `WALLET_CUSTODY_ENABLED=true` and `PAYOUT_AUTOMATION_ENABLED=true`; never point it at a Mainnet mnemonic, address, API endpoint, or funded wallet.

## 1. Isolation and preflight

- Use two separately controlled Testnet wallets: seller and buyer. Use a third, dedicated Testnet escrow wallet for `ESCROW_MNEMONIC` / `ESCROW_ADDRESS`, and a Testnet fee-recipient wallet for `FEE_WALLET`.
- Fund only those Testnet wallets with Testnet TON. Confirm every address in a Testnet explorer before starting.
- Set `TON_NETWORK=testnet` and a Testnet TONAPI key. Confirm the application reports the Testnet network and uses `https://testnet.tonapi.io`.
- Keep production secrets out of the Testnet environment. Do not copy a production mnemonic or production database URL into this rehearsal.
- Use a disposable PostgreSQL database and apply the current `schema.sql`. Save the schema migration output.
- Start the API and the dedicated worker from the same Testnet environment. Do not run multiple workers; the advisory lock should reject a second worker.
- Capture the deployed commit SHA, environment name (not secret values), wallet addresses, and start time in the test record.

**Payout safety:** Testnet and Mainnet chain payouts both require `WALLET_CUSTODY_ENABLED=true` and `PAYOUT_AUTOMATION_ENABLED=true`. Keep both false during setup and ingestion checks. For the supervised Testnet payout rehearsal only, enable both flags on the isolated Testnet worker after verifying that it contains only a dedicated Testnet mnemonic, Testnet addresses, Testnet TONAPI key, and a disposable Testnet database. Never put Mainnet signing material in the Testnet environment. The worker also requires `TESTNET_PAYOUT_REHEARSAL_ENABLED=true`, `API_BACKGROUND_TASKS_ENABLED=false`, `WORKER_BLOCKCHAIN_WATCHER_ENABLED=true`, and `WORKER_TELEGRAM_POLLING_ENABLED=true`; its API service must remain read-only with both payout flags false. The extra rehearsal flag is Testnet-only and defaults to false. These settings are documentation for a separately approved rehearsal, not instructions to enable them in the current live environment.

## Read-only preflight (must pass before rehearsal setup)

Run this command in the API/read-only environment after the disposable Testnet database and public wallet addresses are configured:

```bash
python scripts/testnet_readonly_preflight.py \
  --seller-wallet <SELLER_TESTNET_ADDRESS> \
  --buyer-wallet <BUYER_TESTNET_ADDRESS> \
  --nft-address <TESTNET_NFT_ITEM_ADDRESS>
```

The command performs TONAPI account/NFT GET requests and PostgreSQL SELECT queries only. It checks the official Testnet endpoint, reachable escrow/fee/seller/buyer accounts, that the NFT is currently owned by the seller, and that the required schema tables exist. It fails if the API environment contains `ESCROW_MNEMONIC`, if custody/payout automation is enabled, or if the legacy high-level event decoder is enabled. It never loads a signer, sends TON/NFT, or changes database rows. Do not run it in the signing-worker environment. A pass is only infrastructure preflight, not authorization to enable payouts.

## 2. Happy-path: two-wallet chain deal

1. Seller connects the seller wallet and creates a deal for a Testnet NFT. Record the deal code, NFT item address, seller address, expected price, fee, gas reserve, and total buyer amount.
2. Buyer opens the deal and connects the buyer wallet. Verify the buyer address is the intended Testnet wallet.
3. Seller transfers the exact NFT item to the Testnet escrow address with the deal-specific comment/instructions shown by the app.
4. Wait for TonAPI indexing. Confirm the worker ingests the transaction, resolves a non-emulated finalized trace, verifies the NFT's current owner is escrow, and changes the deal to `nft_deposited`. Record the inbound transaction hash and explorer URL.
5. Buyer sends exactly `total_buyer_ton` to escrow with the deal-specific payment comment. Do not round the amount or reuse a transaction.
6. Wait for indexing and trace finalization. Confirm the deal changes to `paid` only after exact sender, recipient, amount-in-nanotons, deal match, and finalized trace checks pass.
7. Observe the worker payout sequence: NFT to buyer, sale amount to seller, fee to fee wallet. Confirm each submitted hash is persisted before the next payout step and each recipient-side transfer is independently confirmed.
8. Confirm the deal reaches `completed`; verify NFT ownership at buyer, exact TON received by seller and fee wallet, and all three payout hashes in the database / admin reconciliation view.

## 3. Negative and recovery scenarios

Run each scenario with a fresh deal or fresh Testnet wallet state. Record expected state and actual state.

| Scenario | Expected result |
|---|---|
| NFT transfer from a wallet other than the registered seller | No deal transition; no payment accepted |
| NFT item address or escrow recipient does not match the deal | No `nft_deposited` transition |
| Buyer sends less than the exact expected amount, even by 1 nanoton | No `paid` transition |
| Payment comes from a different buyer wallet or to a different escrow address | No `paid` transition |
| Same finalized transaction is delivered twice | Second delivery has no business side effect |
| Trace is emulated, incomplete, bounced, failed, or still pending | Keep evidence pending; do not advance the deal |
| TonAPI is temporarily unavailable / indexing is delayed | Retry evidence lookup; do not invent success or submit a second payment |
| Worker is stopped before a payout starts | Pending payout may be claimed once after restart |
| Worker stops after a broadcast hash was persisted | Stale in-flight payout moves to `manual_review`; reconcile the exact hash on-chain before any operator action |
| A payout step fails after an earlier step succeeded | Deal remains in manual review with prior step hashes retained; never blindly repeat a transfer |

| Worker stops during an internal-wallet NFT payout | Stale `nft_sending` operation moves to `manual_review`; no second NFT transfer is broadcast |
| Worker stops during an NFT refund | Stale `refund_processing` operation moves to `refund_review`; no second refund is broadcast |

For a restart test, deliberately stop the Testnet worker only after observing a payout submission hash in the database. Restart it and verify that the operation is quarantined for reconciliation rather than automatically broadcasting the same step again. Do not simulate this against Mainnet.

## 4. Evidence to retain

For each run, retain:

- commit SHA and sanitized runtime configuration (never secrets or mnemonic words);
- deal code and the seller, buyer, escrow, and fee-wallet Testnet addresses;
- NFT deposit, buyer payment, NFT payout, seller payout, and fee payout hashes;
- explorer URLs and recipient-side transaction evidence;
- observed deal status / payout state after each step;
- worker logs around ingestion, trace refresh, payout submission, restart, and manual review;
- before/after wallet balances and finance reconciliation output;
- pass/fail, timestamps, and a short note for every negative scenario.

## 5. Exit criteria

The rehearsal passes only when the happy path completes with exact values and recipient-side evidence, every negative case leaves the deal in the expected safe state, duplicate delivery is idempotent, and worker restart never causes an ambiguous transfer to be retried automatically.

A successful mocked/unit test suite is not a substitute for this live Testnet rehearsal. A Testnet pass is not a Mainnet security review. Keep PR #5 Draft and keep Mainnet custody/payout automation disabled until the Testnet evidence, disposable-PostgreSQL migration rehearsal, Render worker provisioning, independent security review, and operational sign-off are complete.

## NFT recipient receipt gate

For each NFT payout/refund scenario, inspect the recipient account transaction history and confirm the TEP-62 ownership notification identifies the exact NFT item, expected escrow previous owner, and intended recipient. Confirm the receipt trace is finalized and the current NFT owner matches the recipient. A successful escrow broadcast or current-owner-only response is insufficient. Also verify that the admin reconciliation endpoint ignores client-supplied hashes and performs this chain verification itself. Exercise missing notification, wrong NFT item, wrong previous owner, wrong recipient, unfinalized trace, and provider outage; every negative case must remain quarantined without resending or settling.

## Manual recovery rehearsal

1. Cause an interrupted chain payout after an NFT or TON step and confirm it is quarantined.
2. Open the finance panel and use **Сверить все receipts**. It must independently discover and verify the NFT recipient receipt, exact seller TON receipt, and fee receipt. If any leg is absent or mismatched, it must refuse settlement and must not broadcast a replacement.
3. Cause an interrupted NFT refund and confirm it enters `refund_review`.
4. Use **Проверить возврат NFT**. It must confirm the exact NFT item, escrow previous owner, seller recipient, finalized trace, and current seller ownership before marking refunded.
5. Confirm each recovery writes receipt hashes and an admin audit event; replaying the action must not increment completed-deal counters twice.
6. Interrupt a wallet withdrawal after broadcast. Confirm it enters `manual_review`; the admin action must independently verify exact amount, destination, escrow sender, comment, and finalized recipient trace. A missing/mismatched receipt must not unlock the user's balance. For high-value withdrawals, confirm two distinct admin approvals are still required and both approvals refer to the same verified receipt.


## Public Testnet smoke without project addresses

A separate address-free smoke test is available for the API-format stage:

```bash
python scripts/ton_testnet_public_smoke.py
```

It queries the official `https://testnet.tonapi.io` endpoint with a single HTTP GET for the public sample account published in the TON documentation. It validates that the live response contains low-level transaction objects and the fields SnapDeal's decoder relies on (`hash`, `lt`, `in_msg`, `out_msgs`, `success`, `aborted`, `raw`, and transaction type). It requires no project address, API key, database, wallet, or signer and never broadcasts a transaction. The `ton-testnet-readonly-smoke` GitHub Actions job runs this check on PR/push CI.

**Scope limit:** this is a live public-network/API schema smoke test, not a deal-level test. It does not prove that the project's escrow, seller/buyer accounts, or NFT exist on Testnet, and it cannot verify actual NFT ownership, payment matching, payout receipts, or worker recovery without project-specific public addresses and a disposable project database.
