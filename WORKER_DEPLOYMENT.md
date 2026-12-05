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
