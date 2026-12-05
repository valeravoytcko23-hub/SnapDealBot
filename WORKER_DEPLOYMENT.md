# SnapDeal worker deployment notes

The API service and background consumers are intentionally separate:

- `app.main:app` serves HTTP and initializes its own database pool and TON read client.
- `app.worker_main` owns the single Telegram polling loop and the blockchain watcher.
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

For every decoded TON or NFT candidate, the worker fetches the low-level trace (`GET /v2/traces/{transaction_hash}`) and event lifecycle metadata (`GET /v2/events/{transaction_hash}`). It reads only `in_progress` and `last_slice_id` from the event response and never uses high-level actions for financial decisions. A recursive validator requires a non-emulated trace, `in_progress=false`, a non-null finalization slice ID, and every transaction in the trace to report `success=true` and `aborted=false`.

The complete trace and lifecycle metadata are stored alongside the raw transaction. This is evidence for later review, not automatic deal approval. Missing provider data, an emulated trace, a failed child, or an unfinished trace must remain unfinalized. Current NFT ownership and exact deal binding still require independent checks.


Unfinalized candidate traces are rechecked on subsequent worker iterations (up to 50 per cycle). This prevents a trace that was still in progress at first observation from remaining permanently stale. Failed-child traces remain in manual review rather than being repeatedly treated as pending finalization.


If the trace API is temporarily unavailable after the raw transaction has been durably stored, the worker records a `trace_lookup_error` review reason and advances the ingestion cursor. The unresolved candidate is retried from the inbox on later worker cycles, so one provider error does not block ingestion of later account transactions. It remains ineligible for financial approval while trace evidence is missing.


## Independent NFT owner verification

For each recognized TEP-62 ownership notification, the worker separately reads the NFT item's current owner through the NFT API and stores the owner address plus a boolean indicating whether the escrow address is the current owner. Failed lookups and transfers not yet reflected by the indexer remain unverified and are retried on later worker cycles. This is not a deal approval: the previous owner must still match the seller wallet recorded on the deal, and the NFT item must match the deal's expected NFT address before any deal transition.
