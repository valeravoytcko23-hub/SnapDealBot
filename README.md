# SnapDeal
Telegram Mini App and Telegram bot for assisted TON NFT escrow workflows.

## Layout
- `app/`: FastAPI app, bot, database, TON integration, worker, AI client.
- `frontend/`: static Mini App assets.
- `schema.sql`: PostgreSQL schema.
- `render.yaml`: Render Blueprint.

## AI Relay
SnapDeal calls `POST /v1/ask` on your deployed relay using `X-Relay-Secret`. Set `AI_RELAY_URL` to the relay base URL (host root or `/v1`, not `/v1/ask`) and `AI_RELAY_SECRET` to a dedicated secret. Optionally set `AI_RELAY_MODEL`. Store secrets only in Render environment variables.

## Deploy
1. Create a Neon PostgreSQL database and set `DATABASE_URL`.
2. Deploy as a Render Blueprint.
3. Set Telegram, TON and relay secrets in Render. `FEE_WALLET` is required for new deals.
4. Keep `TON_NETWORK=testnet`, `ENABLE_MAINNET_TRADING=false` and `ENABLE_AUTOMATIC_PAYOUTS=false`. Mainnet deal creation and automated refunds are hard-blocked in the application.
5. Automatic payouts are disabled in the worker on every network. A confirmed buyer payment is recorded, but the NFT and TON are not automatically distributed. Treat this as a test/escrow workflow only; do not accept real funds until a reviewed payout state machine, transaction checkpoints, idempotent retries and on-chain reconciliation are implemented and tested.

## Security
Telegram initData is signature-checked and age-limited. Deal details and chat history are restricted to deal participants. AI output is advisory and never authorizes a financial transfer. Never commit bot tokens, API keys, relay secrets or wallet mnemonics.

## Local run
```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```


## Required next steps before real-money use
- Fix and pass CI, then add automated tests for Telegram initData, TONAPI event parsing, sender/amount validation, duplicate events, refund races and database migrations.
- Validate TONAPI event payloads against real Testnet fixtures; never assume sender/recipient are always objects.
- Implement durable payout stages with persisted transaction hashes after each chain operation, reconciliation after process restarts, and a manual operator recovery path. TON transactions cannot be atomic.
- Split the web API and long-running watcher/bot into separately supervised Render services; add monitoring, alerting, backups and restore drills.
- Complete end-to-end Testnet scenarios (successful deal, wrong sender, wrong amount, duplicate event, timeout, refund, partial payout and restart during each step) before considering any Mainnet review.
- Never place mnemonic phrases or relay secrets in GitHub; set them only as encrypted Render environment variables and rotate any credential that was ever committed or shared.
