# SnapDeal worker deployment notes

The API service and background consumers are intentionally separate:

- `app.main:app` serves HTTP and initializes its own database pool and TON read client. It receives only the public `ESCROW_ADDRESS`; it must not receive `ESCROW_MNEMONIC`.
- `app.worker_main` owns the single Telegram polling loop, blockchain watcher, and TON signing wallet. Only this service receives `ESCROW_MNEMONIC`.
- The worker handles SIGINT/SIGTERM, stops polling, cancels the watcher, and closes its database and Telegram connections.
- Telegram updates are preserved on startup (`drop_pending_updates=False`).

## Safe rollout

1. Keep the existing live service and its Testnet settings unchanged while reviewing this branch.
2. Provision the `snapdeal-worker` Render Background Worker only after approving its paid Starter plan and copying the existing required environment variables into it.
3. Deploy the worker first and verify one Telegram poller and one watcher are active.
4. Only then deploy the API-only web service. Do not run both the old combined application and the new worker concurrently for polling.
5. Keep `TON_NETWORK=testnet`, `WALLET_CUSTODY_ENABLED=false`, and `PAYOUT_AUTOMATION_ENABLED=false` until the separate Mainnet release checklist is completed.

This change does not switch any live service to Mainnet and does not enable payouts.


## TON event ingestion checkpoint

The worker now uses TONAPI account-event pagination by logical time (`after_lt`, ascending order) after its first bootstrap page. Each fully handled event is recorded in `ton_processed_events` and advances `ton_event_checkpoints` in one Postgres transaction. If an event handler raises, the cursor is not advanced and the next worker iteration retries it. Events still marked `in_progress` stop the page so the scanner does not skip an unfinished trace.

Important limitation: the current payment/NFT business decoder still consumes TONAPI's high-level `actions`. TONAPI documents these actions as best-effort UI abstractions that may change and explicitly advises against using them for protocol-critical logic. This checkpoint improves restart recovery and bounded pagination, but it does **not** make payment recognition production-safe. Before Mainnet funds are accepted, replace the action decoder with low-level transaction/message parsing and trace finalization checks, then test replay and reconciliation against controlled Testnet transactions.


## Low-level TON transaction reader

The worker's TON service now also exposes the low-level TONAPI blockchain account-transactions endpoint. It returns transaction records with raw BOC, transaction status, inbound message fields and logical time. A strict pure decoder recognizes only successful, non-aborted ordinary transactions containing a non-bounced internal native-TON message to the escrow account with the standard text-comment opcode and decoded text.

This decoder is deliberately **not wired to credit balances or mark deals paid yet**. Before doing that, controlled Testnet fixtures must confirm the provider's decoded-body representation and raw BOC parsing for real transfers, bounced transfers, malformed comments, NFT transfers and failed traces. Unknown formats must remain uncredited and go to reconciliation. High-level event actions remain the current legacy path until the raw decoder is fully validated and atomically replaces it.


## Legacy event decoder safety switch

`TON_HIGH_LEVEL_EVENTS_ENABLED` defaults to `false`. This intentionally pauses financial processing based on TonAPI high-level event actions until the low-level transaction and message decoder has been validated and integrated. It can be enabled only for isolated Testnet experiments; do not enable it on Mainnet. The new low-level reader/decoder is currently an inspection layer and does not credit deposits or mark deals paid.


## Low-level transaction evidence inbox

The worker now polls the escrow account's low-level blockchain transaction endpoint and stores every returned transaction in `ton_transaction_inbox`, keyed by network/account/hash and protected by a second logical-time uniqueness constraint. Raw provider JSON and any strict plain-TON transfer candidate are retained for audit. The transaction cursor advances only after the raw row is present in PostgreSQL.

Every ingested row starts as `pending_review`. This ingestion path does not credit wallet balances, mark deals paid, or initiate payouts. The decoded candidate is only a parser result; it is not proof of deal intent, sender authorization, sufficient amount, or finalized trace. NFT and complex message bodies remain unclassified until a deterministic low-level decoder and trace validation are implemented.

The low-level inbox is now polled independently of the legacy high-level event decoder. The latter remains disabled by default via `TON_HIGH_LEVEL_EVENTS_ENABLED=false`.


### NFT notification recognition (review-only)

A second low-level decoder recognizes the TEP-62 `ownership_assigned` notification opcode (`0x05138d91`) when the inbound message is internal, non-bounced, addressed to escrow, and includes a decoded previous-owner address. It records the NFT item contract (message source) and previous owner as a review candidate only. This is not sufficient to release a deal: the worker must separately verify current on-chain NFT ownership, expected seller/deal binding, finalized trace and replay protection before any state transition. Unrecognized or incomplete NFT message bodies remain unclassified.


## Trace finality evidence

For every decoded TON or NFT candidate, the worker fetches the low-level trace (GET /v2/traces/{transaction_hash}). It does not use high-level event Actions or event lifecycle metadata to make financial decisions. The validator follows TonAPI's documented structural finality rule: the trace and every child trace must be non-emulated; every transaction must be successful and not aborted; every transaction must expose its outgoing-message list; no outgoing message may be an internal message; and every child trace must recursively satisfy the same conditions. Missing fields fail closed.

The complete trace and the validator's method/result are stored alongside the raw transaction. This is evidence for later review, not automatic deal approval. Current NFT ownership and exact deal binding still require independent checks.

Unresolved traces (including provider lookup failures, incomplete trace structures, and traces with pending internal messages) are rechecked on subsequent worker iterations, up to 50 per cycle. Failed transactions remain unfinalized for manual review rather than being treated as successful.

If the trace API is temporarily unavailable after the raw transaction has been durably stored, the worker records trace_lookup_error and advances the ingestion cursor. The unresolved candidate is retried from the inbox on later worker cycles, so one provider error does not block ingestion of later account transactions. It remains ineligible for financial approval while trace evidence is missing.


## Review-only deal matching

Once the trace is structurally finalized, the worker compares candidate evidence with the deal table but does not update deal state. Native TON payment candidates require the deal code in the comment, the registered buyer wallet as sender, the escrow address as recipient, the deal in `nft_deposited`, and an exact nanotons match to `total_buyer_ton`. NFT candidates require a finalized trace, a separately verified current escrow owner, the exact NFT item address, the seller wallet as previous owner, and an `awaiting_nft` deal. Results are stored as `pending`, `matched`, `unmatched`, or `manual_review` in the inbox. A `matched` result is evidence for an authorized settlement workflow only; it does not credit balances, mark a deal paid, or initiate a payout.

## Independent NFT owner verification

For each recognized TEP-62 ownership notification, the worker separately reads the NFT item's current owner through the NFT API and stores the owner address plus a boolean indicating whether the escrow address is the current owner. Failed lookups and transfers not yet reflected by the indexer remain unverified and are retried on later worker cycles. This is not a deal approval: the previous owner must still match the seller wallet recorded on the deal, and the NFT item must match the deal's expected NFT address before any deal transition.


## Escrow signing-key isolation

Set `ESCROW_ADDRESS` to the public address derived from the worker mnemonic on both services. Set `ESCROW_MNEMONIC` only on `snapdeal-worker`; remove it from the web service. Worker startup derives the wallet address and fails if it does not match the configured public address. Never copy the mnemonic into the web service, logs, repository, or support tickets.


## Staged Testnet worker cutover (no signer)

The current live API still owns both Telegram polling and the read-only blockchain watcher. Do **not** start a second worker with either consumer enabled until the API has been cut over; doing so can create duplicate polling and competing watcher loops.

The code now has explicit switches for a controlled handoff:

- `API_BACKGROUND_TASKS_ENABLED=true` (default): existing API behavior remains unchanged.
- `WORKER_BLOCKCHAIN_WATCHER_ENABLED=false` (default): a newly provisioned worker does not compete with the API watcher until explicitly enabled.
- `WORKER_TELEGRAM_POLLING_ENABLED=false` (default): the worker does not compete with API Telegram polling until explicitly enabled.
- The worker loads signing material only when **both** `WALLET_CUSTODY_ENABLED=true` and `PAYOUT_AUTOMATION_ENABLED=true`. With either flag false it initializes a read-only TON client and never derives a wallet from `ESCROW_MNEMONIC`.

Safe read-only handoff sequence once a dedicated Render Background Worker is available:

1. Create a separate Testnet worker using the same disposable Testnet database and Testnet TONAPI configuration. Do not copy any mnemonic; leave both custody/payout flags false.
2. Keep worker watcher and worker Telegram polling disabled while it is first deployed and its logs/DB connection are checked.
3. Disable API background consumers (`API_BACKGROUND_TASKS_ENABLED=false`) and deploy the API. Confirm API health and verify no Telegram polling or blockchain watcher starts in API logs.
4. Enable `WORKER_BLOCKCHAIN_WATCHER_ENABLED=true` on the worker and deploy it. Confirm one watcher is active and the TON transaction inbox/checkpoint advances.
5. Enable `WORKER_TELEGRAM_POLLING_ENABLED=true` only after confirming API polling is stopped. Confirm exactly one Telegram poller is active.
6. Keep `WALLET_CUSTODY_ENABLED=false` and `PAYOUT_AUTOMATION_ENABLED=false` throughout this read-only phase.

**Platform/cost gate:** Render Background Workers require a paid compute plan in the current service setup. This repository change does not create or upgrade a Render service and does not incur a charge. Provisioning the worker is intentionally left as a separate, explicit billing decision. A Testnet payout rehearsal additionally needs separately controlled Testnet wallets, an NFT, a disposable database, and a supervised signing-key configuration; the read-only worker is not authorized to broadcast transactions.


## Read-only Testnet preflight gate

Before a supervised rehearsal, run `python scripts/testnet_readonly_preflight.py` in the API/read-only environment with optional `--seller-wallet`, `--buyer-wallet`, and `--nft-address` arguments. It checks the official Testnet TONAPI endpoint, configured public accounts, optional NFT current ownership, and required PostgreSQL tables using GET/SELECT only. It intentionally fails if the API environment contains `ESCROW_MNEMONIC`, if custody/payout automation is enabled, or if the legacy high-level event decoder is enabled. Never run this script in the signing worker and never treat its success as authorization to enable signing. Keep the worker mnemonic isolated to the dedicated worker and keep both payout flags false until the supervised signing rehearsal has a separate approval.
