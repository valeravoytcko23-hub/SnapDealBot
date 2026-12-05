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
