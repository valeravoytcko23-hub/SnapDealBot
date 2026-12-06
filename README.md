# SnapDeal — Автоматический NFT-гарант в Telegram Mini App (сеть TON)

SnapDeal — Telegram Mini App для NFT-сделок в TON с PostgreSQL, TON Connect и проверкой транзакций через TON API. **Бесплатный Render-режим предназначен для разработки и мониторинга Testnet; он не является гарантированно круглосуточной финансовой инфраструктурой. Автоматические выплаты в этом режиме выключены.**

## Продуктовая стратегия

SnapDeal развивается как NFT-first гарант в TON. План дополнительных категорий, требований к эскроу и этапов безопасного запуска описан в [docs/SNAPDEAL_PRODUCT_BLUEPRINT.md](docs/SNAPDEAL_PRODUCT_BLUEPRINT.md).

## Структура репозитория
- `render.yaml` — один бесплатный Render Web Service без платного Background Worker
- `app/main.py` — FastAPI, Telegram polling и read-only TON watcher в одном web-процессе
- `app/worker_main.py` — отдельный runtime для изолированного подписывающего Worker (платный хост/VPS)
- `app/worker.py` — TON watcher, обработка входящих событий и payout jobs
- `app/config.py` — настройки сети, кошельков, комиссий и безопасных флагов
- `app/database.py` — PostgreSQL, транзакции и блокировки
- `app/ton_service.py` — read-only TON API client и отдельная инициализация signing wallet
- `app/wallet_service.py` — внутренний ledger, депозиты и выводы
- `schema.sql` — схема PostgreSQL и идемпотентные миграции
- `TESTNET_E2E_RUNBOOK.md` — инструкция полного Testnet-прогона
- `deploy/WORKER_VPS.md` — отдельный подписывающий Worker на Ubuntu/Debian VPS
- `frontend/` — Telegram Mini App

## Бесплатный Render-режим

Blueprint создаёт только один Web Service:
```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

Этот процесс обслуживает HTTP, Telegram long polling и read-only TON watcher. В нём **не загружается `ESCROW_MNEMONIC` и не создаётся signing wallet**. В Render должны быть заданы `BOT_TOKEN`, `DATABASE_URL`, `TONAPI_KEY`, `TON_NETWORK=testnet`, публичный `ESCROW_ADDRESS`, `WEBAPP_URL` и остальные используемые приложением настройки. Удалите `ESCROW_MNEMONIC` из Environment существующего Render Web Service, если он там ранее был сохранён.

Telegram polling и TON watcher защищены разными PostgreSQL session-level advisory locks: если во время деплоя старый и новый экземпляры Render временно работают одновременно, только один из них получает право опрашивать Telegram и обрабатывать TON-события/очереди. Экземпляр, не получивший блокировку, ждёт и повторяет попытку; API продолжает обслуживать HTTP-запросы. Блокировки не превращают Free в гарантированно непрерывный хостинг и требуют доступной PostgreSQL.

GitHub Actions workflow `.github/workflows/keepalive.yml` раз в пять минут обращается к `/health`, чтобы по возможности не давать Render Free уснуть. **GitHub не гарантирует точное время запуска расписания**, а Render Free может засыпать; в периоды задержек бот и TON watcher будут временно недоступны. После пробуждения watcher продолжит проверять накопившуюся историю, но этот режим нельзя использовать как гарантию своевременного исполнения финансовых операций.

В этом режиме `WALLET_CUSTODY_ENABLED=false`, `PAYOUT_AUTOMATION_ENABLED=false` и `TESTNET_PAYOUT_REHEARSAL_ENABLED=false`. Сервис может принимать и проверять события, но не отправляет TON/NFT автоматически. Не включайте эти флаги в бесплатном Web Service и не переводите его на Mainnet.

## Отдельный подписывающий Worker

Для автоматических выплат нужен отдельный постоянно работающий процесс с signing mnemonic, изолированным окружением и контролем единственного экземпляра. На бесплатном тарифе этот процесс не предоставляется как постоянный сервис; GitHub Actions/keepalive не заменяют его. На текущем этапе разрешён только контролируемый Testnet-прогон, не Mainnet:
```bash
python -m app.worker_main
```
Используйте отдельный Linux-хост/VPS только когда появится бюджет; до этого не запускайте signing worker и не включайте реальные выплаты. Не помещайте signing mnemonic в публичный API. Для supervised Testnet rehearsal дополнительно требуется `TESTNET_PAYOUT_REHEARSAL_ENABLED=true` вместе с обоими payout-флагами, отдельным Testnet mnemonic, Testnet fee wallet, disposable PostgreSQL и отключёнными API consumers. Worker теперь откажется стартовать при Mainnet, отсутствии ключевых параметров, отсутствии отдельного opt-in или риске второго poller/watcher. Полный Testnet E2E и независимая проверка обязательны до любых реальных выплат.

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
