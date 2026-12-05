# SnapDeal — Автоматический NFT-гарант в Telegram Mini App (сеть TON)

Готовый проект для деплоя на **Render** с базой данных **PostgreSQL (Neon)**, интеграцией **TON Connect**, проверкой блокчейна через **TON API (`tonapi.io`)**, автоматической выплатой активов через `tonutils` и встроенным **ИИ-модулем** (анти-скам проверка NFT и помощник в сделке).

## Структура репозитория
- `render.yaml` — Render Blueprint: HTTP API и отдельный Background Worker
- `app/main.py` — только FastAPI API и Mini App; не запускает Telegram polling или TON watcher
- `app/worker_main.py` — отдельный runtime для Telegram polling и фоновых TON-задач
- `app/worker.py` — watcher, обработка входящих TON-событий и payout jobs
- `app/config.py` — настройки сети, кошельков, комиссий и безопасных флагов
- `app/database.py` — PostgreSQL, транзакции и блокировки
- `app/ton_service.py` — TON API, проверка NFT и транзакций, отправка активов
- `app/wallet_service.py` — внутренний ledger, депозиты и выводы
- `schema.sql` — схема PostgreSQL и идемпотентные миграции
- `TESTNET_E2E_RUNBOOK.md` — инструкция полного Testnet-прогона
- `deploy/WORKER_VPS.md` — запуск отдельного Worker на Ubuntu/Debian VPS без Render Background Worker
- `frontend/` — Telegram Mini App

## Развёртывание

### HTTP API
Существующий Render Web Service обслуживает только HTTP API:
```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```
API использует публичный `ESCROW_ADDRESS`; мнемоника подписи не должна находиться в окружении API.

### Фоновый Worker
Telegram polling и TON watcher должны работать в отдельном постоянно запущенном процессе:
```bash
python -m app.worker_main
```
Worker использует ту же PostgreSQL базу, что и API, и отдельный `ESCROW_MNEMONIC`. PostgreSQL advisory lock не позволяет запустить два активных экземпляра.

Render Blueprint содержит платный Background Worker. Если Render не подходит, разверните Worker на отдельном Linux VPS по инструкции [deploy/WORKER_VPS.md](deploy/WORKER_VPS.md). Не запускайте Worker внутри HTTP API ради обхода тарифа: это смешивает границы доступа к signing mnemonic и может привести к остановке polling при рестарте веб-процесса.

Для локальной установки зависимостей:
```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

## Production hardening notes

- Set `WEBAPP_URL` to the exact public Mini App origin. Additional origins can be comma-separated in `CORS_ALLOWED_ORIGINS`; wildcard origins are not accepted.
- Chain payouts are claimed once and each returned transaction hash is persisted before the next payout step. Interrupted or uncertain payouts are marked for manual reconciliation and are not retried automatically.
- NFT refunds are claimed atomically. If a chain request has an uncertain outcome, the deal is locked for manual reconciliation rather than risking a duplicate NFT transfer.
- Never put `ESCROW_MNEMONIC` in source control or logs. Keep mainnet custody and payout automation disabled until wallet custody, testnet flows, and operational recovery have been independently verified.
- AI output is advisory only and is schema-validated; chain state remains authoritative.


## Wallet financial controls and rollout

The internal wallet is an accounting ledger backed by PostgreSQL. It is not a custodial wallet on its own: TON held in the escrow wallet must always reconcile with user available balances, locked balances, platform reserve, and pending payouts.

### Deposits
- A deposit intent is bound to the exact TON amount and a unique `SDW-...` comment; it expires after two hours.
- Only a successful incoming TON transfer to the escrow wallet with the matching comment and exact nanoton amount is credited automatically.
- Wrong amounts, expired/used comments, unknown comments, and transfers without a valid intent are persisted in `wallet_deposit_reviews` and shown to admins. They are never silently credited.
- Admins can credit a reviewed transfer only when it is linked to a known user intent. Unknown comments must be identified/refunded operationally; the app will not guess the owner.
- The deposit fee is applied to the gross amount; the net amount is written to both the account and immutable ledger.

### Withdrawals
- A request reserves the amount in the user's locked balance.
- An admin must approve the request. Rejection releases the reservation.
- Automatic TON transfer runs only when both `WALLET_CUSTODY_ENABLED=true` and `PAYOUT_AUTOMATION_ENABLED=true`. The defaults are false.
- A transfer that fails or is interrupted after broadcast moves to `manual_review`; the worker never retries an ambiguous transfer automatically. An admin must check TON Explorer and reconcile the transaction hash.
- Never mark a withdrawal paid until the destination, amount, and transaction are confirmed on-chain.

### Disputes
- Admin decisions are explicit: continue the deal or return the NFT to the seller.
- For a paid internal-wallet deal whose NFT payout has not started, returning to the seller atomically releases the buyer's locked balance and writes a compensating ledger entry. The seller then initiates the existing NFT return flow.
- Chain-paid deals and deals with an in-flight/uncertain NFT transfer are not eligible for automatic wallet reversal; they remain on the existing manual chain-reconciliation path.

### VIP and referrals
- VIP is derived from completed deal count or completed TON volume: Silver (3 deals / 50 TON), Gold (10 / 250 TON), Platinum (25 / 1,000 TON).
- VIP commission discounts are configured by `VIP_SILVER_DISCOUNT_PERCENT`, `VIP_GOLD_DISCOUNT_PERCENT`, and `VIP_PLATINUM_DISCOUNT_PERCENT`.
- Referral rewards are credited from completed internal-wallet deal commissions and recorded in the wallet ledger.

### Safe rollout
1. Keep both custody and payout automation flags false in production until wallet ownership, key custody, and accounting reconciliation have been reviewed.
2. Use a dedicated TON Testnet wallet and Testnet TONAPI key. Verify exact deposits, wrong-amount review, duplicate event handling, withdrawal approval/rejection, a successful payout, and worker restart during a payout.
3. Verify that every ledger delta reconciles to `wallet_accounts` and platform ledger totals.
4. Only then consider enabling real deposits and withdrawals. Enabling mainnet flags is an operator decision and is not performed by this deployment.


### Admin roles and NFT collection policy

Existing `ADMIN_TG_IDS` entries retain full superadmin access. For least-privilege access, configure `ADMIN_ROLE_MAP` as a JSON object keyed by Telegram numeric user ID, for example:

```json
{"123456789":["finance"],"234567890":["disputes"],"345678901":["support"]}
```

Roles: `finance` (wallet/deposit/withdrawal/payout operations and finance views), `disputes` (dispute review and resolution), `support` and `operator` (read-only overview). Unknown roles and malformed role maps grant no access. Keep the legacy superadmin list restricted.

Optional NFT safeguards: set `NFT_ALLOWED_COLLECTIONS` to a comma-separated list of normalized TON collection addresses to restrict new deals to those collections. Set `NFT_REQUIRE_VERIFIED=true` to reject NFTs not marked verified by TONAPI. Both safeguards are opt-in for backwards compatibility; configure and validate them before accepting real assets.


### Two-person approval for high-value withdrawals

Withdrawals at or above `HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON` (default: `10` TON) require approval from two distinct finance administrators before entering the worker's approved queue. The first approval is recorded and leaves the withdrawal in `pending_review`; the second distinct administrator completes approval. Repeated approval by the same administrator does not count twice. Lower-value withdrawals retain the existing single-approval flow. Set a threshold appropriate to operational policy before enabling custody; the worker never receives a withdrawal until the database status becomes `approved`.


### Testnet end-to-end rehearsal

Use [`TESTNET_E2E_RUNBOOK.md`](TESTNET_E2E_RUNBOOK.md) for the isolated two-wallet TON Testnet lifecycle, negative cases, worker-restart recovery check, and required evidence. Testnet chain payouts require both `WALLET_CUSTODY_ENABLED=true` and `PAYOUT_AUTOMATION_ENABLED=true`; leave both false except during a controlled rehearsal with dedicated Testnet signing material. A passing unit suite does not replace a live Testnet rehearsal.
