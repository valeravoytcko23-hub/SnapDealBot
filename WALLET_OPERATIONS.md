# SnapDeal Wallet Operations

## Current rollout mode

The wallet schema, user APIs, referral rewards, VIP tiers, disputes and admin review screens are deployed through the normal Render auto-deploy pipeline. Keep `TON_NETWORK=testnet` during acceptance testing.

Mainnet wallet deposits are blocked unless `WALLET_CUSTODY_ENABLED=true`. Automatic mainnet deal payouts are blocked unless `PAYOUT_AUTOMATION_ENABLED=true`. Do not enable either switch until the custody, monitoring, recovery and operational controls have been independently tested.

## Render environment variables

Set these in the SnapDealBot Render service:

- `ADMIN_TG_IDS`: comma-separated numeric Telegram user IDs allowed to access admin endpoints and panel.
- `WALLET_DEPOSIT_FEE_PERCENT`: wallet top-up service fee percentage (default `0.5`).
- `WALLET_MIN_DEPOSIT_TON`: UI minimum top-up amount in TON (default `10`). Smaller confirmed transfers are still credited to avoid stranding funds.
- `WALLET_MIN_WITHDRAW_TON`: minimum withdrawal request (default `1`).
- `WALLET_REFERRAL_REWARD_PERCENT`: referral reward percentage of the platform deal fee (default `10`).
- `WALLET_CUSTODY_ENABLED`: keep `false` until mainnet custody is approved.
- `PAYOUT_AUTOMATION_ENABLED`: keep `false` on mainnet until end-to-end testnet payout and manual-reconciliation procedures are verified.

Existing required variables remain `DATABASE_URL`, `BOT_TOKEN`, `TONAPI_KEY`, and `ESCROW_MNEMONIC`. Never place mnemonic words in GitHub or client-side code.

## Deposit flow

A user creates a one-time memo in the Mini App, then sends TON to the escrow wallet with that exact memo. The watcher credits the matching unexpired intent once, records gross amount, service fee and net credit, and writes an immutable ledger entry. A memo is single-use. The current watcher polls the latest TonAPI event window; production mainnet operation still needs durable cursor-based reconciliation and a manual unmatched-deposit recovery queue.

## Withdrawal flow

A user request moves funds from available to locked balance in one database transaction. An admin either rejects it (releasing the hold) or sends the TON transfer outside the app and records the resulting transaction hash in the admin panel. The app does not sign withdrawal transactions automatically. Verify destination, amount and on-chain transaction independently before marking paid.

## Disputes

Opening a dispute changes the deal to `disputed`, preventing the normal payment transition. Admin resolution records the decision only; asset transfers are a separate manual operation. Never resolve a dispute by text alone without reconciling the NFT and TON held in escrow.

## Known rollout limitations

- Buyers can fund a deal from internal available balance. The buyer amount is held, the NFT is sent and ownership is checked, then seller proceeds are credited to the seller's internal balance; platform fee and gas reserve are tracked separately. Existing external payments still use TON Connect.
- Chain payout attempts are atomically claimed in the database, and each returned NFT/seller/fee transaction hash is persisted before the next step. A failure moves the deal to manual review; the admin-only `/api/admin/chain-payouts` endpoint lists pending and interrupted payouts. This reduces duplicate-send risk but does not make sequential chain transfers atomic; a crash between broadcast and hash persistence still requires independent explorer reconciliation.
- Interrupted `refund_processing` jobs and internal-wallet `nft_sending` jobs are now quarantined to `refund_review` / `manual_review` after a stale timeout, even when payout automation is disabled. They are never automatically requeued; an operator must reconcile the NFT's current owner and transaction trace before any further action.
- TON transaction hashes retain their original case when stored and queried. The schema bootstrap repairs historical inbox hashes from their raw transaction JSON and realigns the saved transaction cursor; ambiguous hash collisions are intentionally left unchanged for manual review.
- NFT refund requests are atomically claimed. Uncertain send outcomes move the deal to `refund_review` and must be reconciled manually; do not retry the refund blindly.
- TonAPI watcher pagination/cursor persistence and unmatched deposit review are required before relying on the wallet for unrestricted mainnet custody.
- VIP tiers are calculated from completed deal count or cumulative deal volume; tier discounts are applied to new deal fees (Silver 5%, Gold 10%, Platinum 15% by default).
- Referral rewards are credited only from internal-wallet deal platform reserves; external-chain deal fees are paid out to the configured fee wallet and do not fund internal referral liabilities.


## Browser origin policy

Credentialed CORS is restricted to the origin derived from `WEBAPP_URL`. If a separate trusted browser origin is needed, add it to `CORS_ALLOWED_ORIGINS` as a comma-separated list of exact origins (scheme and host, no paths). Wildcard origins are intentionally ignored.

## NFT payout receipt verification

NFT delivery is not considered settled from the escrow-side broadcast hash or a current-owner lookup alone. The recipient account must expose a TEP-62 `ownership_assigned` notification for the exact NFT item, with `previous_owner` equal to the configured escrow wallet and recipient equal to the intended buyer/seller. The notification trace must pass the finalized-trace validator, and a fresh NFT lookup must confirm the current owner. Chain payouts, internal-wallet NFT payouts, and NFT refunds use this verification before progressing. Admin recovery of an internal-wallet NFT payout no longer accepts a pasted transaction hash; the API independently discovers and verifies the recipient receipt. If the provider cannot return complete evidence, the operation remains in manual review.

## Finance-admin reconciliation endpoints

- `POST /api/admin/chain-payouts/{deal_code}/reconcile` independently verifies the NFT recipient receipt, exact seller TON amount/comment/sender, and the fee receipt (or the zero-fee marker). It settles the deal only after the complete receipt set is verified; it never broadcasts a missing payment.
- `POST /api/admin/refunds/{deal_code}/reconcile` independently verifies the seller's NFT receipt before moving a quarantined refund to `refunded`.
- Both endpoints require finance-admin permission, persist receipt hashes separately, and write an audit event. They accept no caller-supplied transaction hashes.
- `POST /api/admin/withdrawals/{withdrawal_id}/paid` also independently verifies the exact TON amount, destination, escrow sender, operation comment, and finalized recipient trace before unlocking the withdrawal. It accepts no pasted hash; high-value two-admin approval remains in force. Sender broadcast and recipient receipt hashes are stored separately.
