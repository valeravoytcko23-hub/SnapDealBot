# Run the SnapDeal worker on an independent Linux host

This is an alternative to a paid Render Background Worker. It keeps the API on its current host and runs only Telegram polling and TON background jobs on a separate Ubuntu/Debian VPS.

**Do not merge PR #5 until this worker is installed, connected to the same database, and verified.** The current API is HTTP-only; it does not run Telegram polling or the chain watcher.

## Requirements

- Ubuntu 22.04/24.04 or Debian 12 server with outbound HTTPS access.
- A public/reachable Neon PostgreSQL connection string for the same database used by the API.
- Telegram bot token, TONAPI key, public escrow address, and (only for a controlled Testnet payout rehearsal) a dedicated Testnet escrow mnemonic.
- Keep the worker host private. Do not expose a worker HTTP port.

## Install

Run as a sudo-capable administrator:

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip git
sudo useradd --system --create-home --home-dir /var/lib/snapdealbot --shell /usr/sbin/nologin snapdeal
sudo install -d -o snapdeal -g snapdeal /opt/snapdealbot
sudo install -d -o root -g snapdeal -m 0750 /etc/snapdealbot
```

Clone the repository and check out the exact approved branch/commit:

```bash
sudo -u snapdeal git clone https://github.com/valeravoytcko23-hub/SnapDealBot.git /opt/snapdealbot
cd /opt/snapdealbot
sudo -u snapdeal git checkout snapdeal-2.0-mainnet-hardening
sudo -u snapdeal python3 -m venv .venv
sudo -u snapdeal .venv/bin/pip install --upgrade pip
sudo -u snapdeal .venv/bin/pip install -r requirements.txt
```

Do not blindly track a moving branch in production. After review, pin the checkout to the exact commit approved for the worker rollout.

## Configure secrets

Create `/etc/snapdealbot/worker.env` as root. Never commit this file or paste its contents into chat or logs.

Minimum variables:

```dotenv
BOT_TOKEN=REPLACE_WITH_TELEGRAM_BOT_TOKEN
BOT_USERNAME=REPLACE_WITH_BOT_USERNAME
WEBAPP_URL=https://YOUR_EXISTING_MINI_APP_ORIGIN
DATABASE_URL=REPLACE_WITH_NEON_POSTGRES_CONNECTION_STRING
TON_NETWORK=testnet
TONAPI_KEY=REPLACE_WITH_TESTNET_TONAPI_KEY
ESCROW_ADDRESS=REPLACE_WITH_TESTNET_ESCROW_ADDRESS
ESCROW_MNEMONIC=
FEE_WALLET=REPLACE_WITH_TESTNET_FEE_WALLET
WALLET_CUSTODY_ENABLED=false
PAYOUT_AUTOMATION_ENABLED=false
ADMIN_TG_IDS=REPLACE_WITH_ADMIN_TELEGRAM_IDS
```

Then lock down the file:

```bash
sudo chown root:snapdeal /etc/snapdealbot/worker.env
sudo chmod 0640 /etc/snapdealbot/worker.env
```

Important:
- Use the exact same `DATABASE_URL` as the API, but do not expose the database publicly beyond the provider's required connection endpoint and TLS.
- `TON_NETWORK=testnet` is intentional. Use only Testnet addresses and a Testnet TONAPI key.
- Leave both payout flags false during initial startup and ingestion checks.
- Do not put a Mainnet mnemonic on this host. Do not enable Mainnet custody or payouts.
- For the controlled Testnet payout rehearsal only, use a fresh, dedicated Testnet escrow wallet. Add its Testnet mnemonic to this file locally, verify that its derived address matches `ESCROW_ADDRESS`, and enable both flags only for the supervised rehearsal. Never send mnemonic words to ChatGPT or commit them.

## Install and start the systemd service

Copy the repository unit file and enable it:

```bash
sudo cp /opt/snapdealbot/deploy/snapdeal-worker.service /etc/systemd/system/snapdeal-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now snapdeal-worker
sudo systemctl status snapdeal-worker --no-pager
sudo journalctl -u snapdeal-worker -n 100 --no-pager
```

The worker uses a PostgreSQL advisory lock. If another worker is already running against the same database, this instance must fail startup rather than run a second Telegram poller.

## Verification checklist

1. Confirm `systemctl status snapdeal-worker` reports active/running.
2. Confirm logs show the worker lock was acquired, the blockchain watcher started, and Telegram polling started.
3. Confirm the API's existing `/health` endpoint still reports healthy.
4. Confirm there is exactly one worker process connected to the production database.
5. Keep payout flags false until the isolated Testnet runbook is performed with dedicated Testnet wallets.
6. Rehearse restart and confirm ambiguous payout submissions enter manual review rather than being rebroadcast.
7. Save the commit SHA, sanitized configuration (no secrets), worker logs, and Testnet transaction evidence.

## Operations

```bash
sudo systemctl restart snapdeal-worker
sudo systemctl stop snapdeal-worker
sudo systemctl start snapdeal-worker
sudo journalctl -u snapdeal-worker -f
```

This VPS is a continuously running service and may incur hosting charges. Choose a provider and plan you can lawfully access and pay for. A free GitHub Actions runner is not a reliable replacement for a persistent Telegram poller and signer.
