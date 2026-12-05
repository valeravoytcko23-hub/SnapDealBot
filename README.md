# SnapDeal — Автоматический NFT-гарант в Telegram Mini App (сеть TON)

Готовый проект для деплоя на **Render** с базой данных **PostgreSQL (Neon)**, интеграцией **TON Connect**, проверкой блокчейна через **TON API (`tonapi.io`)**, автоматической выплатой активов через `tonutils` и встроенным **ИИ-модулем** (анти-скам проверка NFT и помощник в сделке).

## Структура репозитория
- `render.yaml` — конфигурация деплоя на Render
- `requirements.txt` — зависимости Python
- `schema.sql` — таблицы PostgreSQL (`users`, `deals`, `transactions_log`, `deal_messages`)
- `app/config.py` — настройки, экономика (`5%`, минимум `0.2 TON`, резерв газа `0.15 TON`, таймер `20 мин`)
- `app/database.py` — работа с PostgreSQL и блокировками транзакций (`FOR UPDATE`)
- `app/ton_service.py` — работа с TON API, проверка NFT и отправка NFT/TON с `ESCROW_WALLET`
- `app/ai_service.py` — ИИ-проверка коллекций на подделки и чат-помощник внутри сделки
- `app/worker.py` — фоновый воркер отслеживания входящих NFT и оплат в сети TON
- `app/bot.py` — Telegram-бот (`aiogram 3`) и уведомления
- `app/main.py` — FastAPI API + статика Mini App
- `frontend/` — интерфейс Mini App в графитово-тёмной теме с неоново-голубыми и золотыми акцентами

## Как запустить на Render
1. Создайте новый репозиторий на GitHub и загрузите все файлы из архива.
2. Зарегистрируйте бесплатный API-ключ на [tonapi.io](https://tonapi.io).
3. Создайте 2 новых кошелька в Tonkeeper:
   - **Кошелёк гаранта (`ESCROW_MNEMONIC`)** — 24 слова сид-фразы (пополните его на ~`0.5–1 TON` для стартового газа).
   - **Кошелёк прибыли (`FEE_WALLET`)** — публичный адрес `UQ...`, куда автоматически улетает ваша комиссия `5%`.
4. На **Render** нажмите **New + → Blueprint** (или **Web Service**), подключите репозиторий и заполните переменные окружения из `.env.example`:
   - `BOT_TOKEN`, `BOT_USERNAME`, `WEBAPP_URL`
   - `DATABASE_URL` (строка подключения из Neon)
   - `TONAPI_KEY`, `ESCROW_MNEMONIC`, `FEE_WALLET`
   - `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL`
5. В `@BotFather` пропишите адрес вашего Render-сервиса в настройках кнопки меню / Web App.


## Production hardening notes

- Set `WEBAPP_URL` to the exact public Mini App origin. Additional origins can be comma-separated in `CORS_ALLOWED_ORIGINS`; wildcard origins are not accepted.
- Chain payouts are claimed once and each returned transaction hash is persisted before the next payout step. Interrupted or uncertain payouts are marked for manual reconciliation and are not retried automatically.
- NFT refunds are claimed atomically. If a chain request has an uncertain outcome, the deal is locked for manual reconciliation rather than risking a duplicate NFT transfer.
- Never put `ESCROW_MNEMONIC` in source control or logs. Keep mainnet custody and payout automation disabled until wallet custody, testnet flows, and operational recovery have been independently verified.
- AI output is advisory only and is schema-validated; chain state remains authoritative.
