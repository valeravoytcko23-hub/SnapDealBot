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
4. Keep `TON_NETWORK=testnet`, `ENABLE_MAINNET_TRADING=false` and `ENABLE_AUTOMATIC_PAYOUTS=false` until deposit, payment, refund and payout recovery are tested.
5. On-chain transfers are separate transactions, not atomic. Do not enable `ENABLE_MAINNET_TRADING` or automatic Mainnet payouts until reconciliation and operational recovery exist and have been tested.

## Security
Telegram initData is signature-checked and age-limited. Deal details and chat history are restricted to deal participants. AI output is advisory and never authorizes a financial transfer. Never commit bot tokens, API keys, relay secrets or wallet mnemonics.

## Local run
```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
