# Container deployment for the SnapDeal background worker

This is a provider-neutral alternative to installing Python directly on a VPS. It builds only the dedicated worker process; it does not deploy the HTTP API and does not provision hosting.

## Build

From the repository root:

```bash
docker build -f deploy/worker.Dockerfile -t snapdeal-worker .
```

## Run

Provide environment variables through your container platform's secret manager (never bake them into the image):

- `BOT_TOKEN`, `BOT_USERNAME`, `WEBAPP_URL`
- `DATABASE_URL` (same Neon database as the API)
- `TON_NETWORK=testnet`, `TONAPI_KEY`, `ESCROW_ADDRESS`
- `FEE_WALLET`, `ADMIN_TG_IDS`
- `WALLET_CUSTODY_ENABLED=false`
- `PAYOUT_AUTOMATION_ENABLED=false`

Do not set `ESCROW_MNEMONIC` for initial ingestion-only verification. Never provide a Mainnet mnemonic. A dedicated Testnet mnemonic is only considered for a separately supervised payout rehearsal.

Configure the platform to:
- run one replica only;
- restart the container on failure;
- send SIGTERM for graceful shutdown;
- keep the process continuously running (not a request-driven or scale-to-zero function);
- use outbound HTTPS and PostgreSQL TLS;
- store secrets outside the image and logs.

The PostgreSQL advisory lock is a second line of defense against duplicate workers, not a substitute for configuring one replica.

## Cost and safety

This file only prepares a deployable image. It does not create an account, provision compute, or incur charges. A continuously running worker may require a paid plan; check the provider's current pricing before deployment. Free request-based/serverless tiers and scheduled CI runners are not reliable substitutes for a persistent Telegram poller.

Keep both payout flags false during startup and ingestion checks. Do not merge PR #5 or enable Mainnet custody/payouts based solely on a successful container build.
