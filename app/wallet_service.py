import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
import asyncpg
from app.config import settings

NINE = Decimal("0.000000001")


class WalletService:
    def __init__(self):
        self.pool = None

    def bind(self, pool):
        self.pool = pool

    def _pool(self):
        if self.pool is None:
            raise RuntimeError("Wallet database is not initialized")
        return self.pool

    async def create_deposit_intent(self, user_id: int) -> dict:
        pool = self._pool()
        memo = "SDW-" + secrets.token_hex(8).upper()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING",
                    user_id,
                )
                row = await conn.fetchrow(
                    """INSERT INTO wallet_deposit_intents(user_id,memo,expires_at)
                       VALUES($1,$2,NOW()+INTERVAL '2 hours') RETURNING id,memo,expires_at""",
                    user_id, memo,
                )
        return {
            "intent_id": row["id"], "memo": row["memo"],
            "expires_at": row["expires_at"].isoformat(),
            "address": settings.WALLET_DEPOSIT_ADDRESS,
            "network": settings.TON_NETWORK,
            "minimum_ton": str(settings.WALLET_MIN_DEPOSIT_TON),
            "fee_percent": str(settings.WALLET_DEPOSIT_FEE_PERCENT),
        }

    async def credit_deposit(self, tx_id: str, memo: str, sender: str, gross: Decimal) -> dict | None:
        pool = self._pool()
        gross = Decimal(gross).quantize(NINE, rounding=ROUND_DOWN)
        # Credit any positive confirmed transfer, even below the UI's suggested minimum,
        # so a small accidental deposit is never silently stranded in the escrow wallet.
        if gross <= 0:
            return None
        fee = (gross * settings.WALLET_DEPOSIT_FEE_PERCENT / Decimal("100")).quantize(NINE, rounding=ROUND_DOWN)
        credited = gross - fee
        async with pool.acquire() as conn:
            async with conn.transaction():
                if await conn.fetchval("SELECT 1 FROM wallet_deposits WHERE chain_tx_id=$1", tx_id):
                    return None
                intent = await conn.fetchrow(
                    """SELECT * FROM wallet_deposit_intents
                       WHERE memo=$1 AND status='pending' AND expires_at>NOW()
                       FOR UPDATE""", memo.strip().upper()
                )
                if not intent:
                    return None
                user_id = intent["user_id"]
                await conn.execute(
                    "INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", user_id
                )
                await conn.execute(
                    """INSERT INTO wallet_deposits(user_id,intent_id,chain_tx_id,sender_wallet,gross_ton,fee_ton,credited_ton)
                       VALUES($1,$2,$3,$4,$5,$6,$7)""",
                    user_id, intent["id"], tx_id, sender, gross, fee, credited
                )
                await conn.execute(
                    "UPDATE wallet_accounts SET available_ton=available_ton+$2, updated_at=NOW() WHERE user_id=$1",
                    user_id, credited
                )
                await conn.execute("UPDATE wallet_platform_account SET balance_ton=balance_ton+$1 WHERE id=1", fee)
                await conn.execute(
                    """INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
                       VALUES('deposit_fee',$1,$2,$3)""",
                    fee, tx_id, "platform-deposit-fee:" + tx_id
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,idempotency_key,reference_type,reference_id,details)
                       VALUES($1,'deposit',$2,$3,'deposit',$4,jsonb_build_object('gross_ton',$5::text,'fee_ton',$6::text,'sender',$7::text))""",
                    user_id, credited, "deposit:" + tx_id, tx_id, str(gross), str(fee), sender or ""
                )
                await conn.execute(
                    "UPDATE wallet_deposit_intents SET status='credited' WHERE id=$1", intent["id"]
                )
                return {"user_id": user_id, "gross_ton": str(gross), "fee_ton": str(fee), "credited_ton": str(credited)}

    async def summary(self, user_id: int) -> dict:
        pool = self._pool()
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", user_id)
            row = await conn.fetchrow("SELECT available_ton,locked_ton FROM wallet_accounts WHERE user_id=$1", user_id)
            user = await conn.fetchrow("SELECT referred_by,deals_completed FROM users WHERE id=$1", user_id)
            referral_count = await conn.fetchval("SELECT COUNT(*) FROM users WHERE referred_by=$1", user_id)
            volume = await conn.fetchval(
                """SELECT COALESCE(SUM(price_ton),0) FROM deals
                   WHERE status='completed' AND (seller_id=$1 OR buyer_id=$1)""", user_id
            )
            volume = Decimal(str(volume or 0))
            deals = int(user["deals_completed"] or 0) if user else 0
            tier = "platinum" if deals >= 25 or volume >= 1000 else "gold" if deals >= 10 or volume >= 250 else "silver" if deals >= 3 or volume >= 50 else "standard"
            await conn.execute("UPDATE users SET vip_tier=$2 WHERE id=$1", user_id, tier)
            return {
                "available_ton": str(row["available_ton"]),
                "locked_ton": str(row["locked_ton"]),
                "total_ton": str(row["available_ton"] + row["locked_ton"]),
                "vip_tier": tier, "deals_completed": deals,
                "volume_ton": str(volume), "referrals": int(referral_count or 0),
                "referral_code": str(user_id),
                "network": settings.TON_NETWORK,
                "minimum_deposit_ton": str(settings.WALLET_MIN_DEPOSIT_TON),
                "minimum_withdraw_ton": str(settings.WALLET_MIN_WITHDRAW_TON),
            }

    async def history(self, user_id: int, limit: int = 50) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id,entry_type,available_delta,locked_delta,reference_type,reference_id,details,created_at
                   FROM wallet_ledger WHERE user_id=$1 ORDER BY id DESC LIMIT $2""", user_id, limit
            )
            return [{
                "id": r["id"], "type": r["entry_type"],
                "available_delta": str(r["available_delta"]), "locked_delta": str(r["locked_delta"]),
                "reference_type": r["reference_type"], "reference_id": r["reference_id"],
                "details": r["details"], "created_at": r["created_at"].isoformat()
            } for r in rows]

    async def request_withdrawal(self, user_id: int, amount: Decimal, destination: str) -> dict:
        pool = self._pool()
        amount = Decimal(amount).quantize(NINE, rounding=ROUND_DOWN)
        if amount <= 0 or amount < settings.WALLET_MIN_WITHDRAW_TON:
            raise ValueError(f"Минимальный вывод: {settings.WALLET_MIN_WITHDRAW_TON} TON")
        if not destination or len(destination) > 128:
            raise ValueError("Укажите корректный TON-адрес")
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", user_id)
                account = await conn.fetchrow("SELECT * FROM wallet_accounts WHERE user_id=$1 FOR UPDATE", user_id)
                if account["available_ton"] < amount:
                    raise ValueError("Недостаточно доступного баланса")
                row = await conn.fetchrow(
                    """INSERT INTO wallet_withdrawals(user_id,amount_ton,destination_wallet)
                       VALUES($1,$2,$3) RETURNING id,status,amount_ton,destination_wallet,created_at""",
                    user_id, amount, destination
                )
                await conn.execute(
                    "UPDATE wallet_accounts SET available_ton=available_ton-$2, locked_ton=locked_ton+$2, updated_at=NOW() WHERE user_id=$1",
                    user_id, amount
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id)
                       VALUES($1,'withdrawal_hold',$2,$3,$4,'withdrawal',$5)""",
                    user_id, -amount, amount, f"withdrawal-hold:{row['id']}", str(row["id"])
                )
                return {"id": row["id"], "status": row["status"], "amount_ton": str(amount), "destination_wallet": destination}

    async def referral_summary(self, user_id: int) -> dict:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT u.id,u.username,u.created_at,
                          COALESCE((SELECT SUM(r.amount_ton) FROM referral_rewards r WHERE r.referred_id=u.id),0) AS earned
                   FROM users u WHERE u.referred_by=$1 ORDER BY u.created_at DESC LIMIT 100""", user_id
            )
            total = await conn.fetchval("SELECT COALESCE(SUM(amount_ton),0) FROM referral_rewards WHERE referrer_id=$1", user_id)
            return {
                "link": f"https://t.me/{settings.BOT_USERNAME}?start=ref_{user_id}",
                "count": len(rows), "earned_ton": str(total or 0),
                "items": [{"username": r["username"], "created_at": r["created_at"].isoformat(), "earned_ton": str(r["earned"])} for r in rows]
            }

    async def open_dispute(self, deal_code: str, user_id: int, reason: str) -> dict:
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                deal = await conn.fetchrow("SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE", deal_code.upper())
                if not deal:
                    raise ValueError("Сделка не найдена")
                if user_id not in (deal["seller_id"], deal["buyer_id"], deal["creator_id"]):
                    raise PermissionError("Только участник сделки может открыть спор")
                if deal["status"] not in ("nft_deposited", "awaiting_nft_return"):
                    raise ValueError("На текущем этапе спор нельзя открыть через приложение")
                existing = await conn.fetchval("SELECT 1 FROM deal_disputes WHERE deal_code=$1", deal_code.upper())
                if existing:
                    raise ValueError("По этой сделке уже открыт спор")
                dispute = await conn.fetchrow(
                    """INSERT INTO deal_disputes(deal_code,opened_by,reason)
                       VALUES($1,$2,$3) RETURNING id,status,created_at""", deal_code.upper(), user_id, reason.strip()
                )
                await conn.execute("UPDATE deals SET status='disputed',updated_at=NOW() WHERE deal_code=$1", deal_code.upper())
                return {"id": dispute["id"], "status": dispute["status"], "created_at": dispute["created_at"].isoformat()}

    async def admin_overview(self) -> dict:
        pool = self._pool()
        async with pool.acquire() as conn:
            users = await conn.fetchval("SELECT COUNT(*) FROM users")
            open_disputes = await conn.fetchval("SELECT COUNT(*) FROM deal_disputes WHERE status='open'")
            pending_withdrawals = await conn.fetchval("SELECT COUNT(*) FROM wallet_withdrawals WHERE status='pending_review'")
            pending_wallet_payouts = await conn.fetchval("SELECT COUNT(*) FROM deals WHERE payment_source='wallet' AND status='paid' AND payout_state IN ('nft_sending','manual_review','nft_sent')")
            deposits = await conn.fetchval("SELECT COALESCE(SUM(gross_ton),0) FROM wallet_deposits")
            accounts = await conn.fetchrow("SELECT COALESCE(SUM(available_ton),0) AS available,COALESCE(SUM(locked_ton),0) AS locked FROM wallet_accounts")
            platform = await conn.fetchval("SELECT balance_ton FROM wallet_platform_account WHERE id=1")
            return {"users": int(users), "open_disputes": int(open_disputes), "pending_withdrawals": int(pending_withdrawals), "pending_wallet_payouts": int(pending_wallet_payouts),
                    "gross_deposits_ton": str(deposits), "user_available_ton": str(accounts["available"]), "user_locked_ton": str(accounts["locked"]), "platform_reserve_ton": str(platform or 0)}

    async def admin_withdrawals(self, limit: int = 100) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT w.*,u.username FROM wallet_withdrawals w JOIN users u ON u.id=w.user_id
                   WHERE w.status IN ('pending_review','approved','manual_review') ORDER BY w.created_at LIMIT $1""", limit
            )
            return [{"id":r["id"],"user_id":r["user_id"],"username":r["username"],"amount_ton":str(r["amount_ton"]),
                     "destination_wallet":r["destination_wallet"],"status":r["status"],"created_at":r["created_at"].isoformat()} for r in rows]

    async def reject_withdrawal(self, withdrawal_id: int, admin_id: int, note: str) -> None:
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM wallet_withdrawals WHERE id=$1 FOR UPDATE", withdrawal_id)
                if not row or row["status"] != "pending_review":
                    raise ValueError("Заявка не найдена или уже обработана")
                await conn.execute("UPDATE wallet_withdrawals SET status='rejected',reviewed_by=$2,review_note=$3,updated_at=NOW() WHERE id=$1", withdrawal_id, admin_id, note[:500])
                await conn.execute("UPDATE wallet_accounts SET available_ton=available_ton+$2,locked_ton=locked_ton-$2,updated_at=NOW() WHERE user_id=$1", row["user_id"], row["amount_ton"])
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id)
                       VALUES($1,'withdrawal_released',$2,$3,$4,'withdrawal',$5)""",
                    row["user_id"], row["amount_ton"], -row["amount_ton"], f"withdrawal-release:{withdrawal_id}", str(withdrawal_id)
                )

    async def mark_withdrawal_paid(self, withdrawal_id: int, admin_id: int, tx_hash: str) -> None:
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM wallet_withdrawals WHERE id=$1 FOR UPDATE", withdrawal_id)
                if not row or row["status"] not in ("pending_review","approved","manual_review"):
                    raise ValueError("Заявка не найдена или уже обработана")
                await conn.execute(
                    "UPDATE wallet_withdrawals SET status='paid',payout_tx=$2,reviewed_by=$3,updated_at=NOW() WHERE id=$1",
                    withdrawal_id, tx_hash, admin_id
                )
                await conn.execute("UPDATE wallet_accounts SET locked_ton=locked_ton-$2,updated_at=NOW() WHERE user_id=$1", row["user_id"], row["amount_ton"])
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,locked_delta,idempotency_key,reference_type,reference_id,details)
                       VALUES($1,'withdrawal_paid',$2,$3,'withdrawal',$4,jsonb_build_object('tx_hash',$5::text))""",
                    row["user_id"], -row["amount_ton"], f"withdrawal-paid:{withdrawal_id}", str(withdrawal_id), tx_hash
                )


    async def attach_referral(self, user_id: int, referrer_id: int) -> bool:
        if user_id == referrer_id:
            return False
        pool = self._pool()
        async with pool.acquire() as conn:
            referrer = await conn.fetchval("SELECT id FROM users WHERE id=$1", referrer_id)
            if not referrer:
                return False
            result = await conn.execute(
                "UPDATE users SET referred_by=$2 WHERE id=$1 AND referred_by IS NULL",
                user_id, referrer_id
            )
            return result.endswith("1")

    async def admin_disputes(self, limit: int = 100) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT d.*,u.username FROM deal_disputes d
                   JOIN users u ON u.id=d.opened_by
                   WHERE d.status='open' ORDER BY d.created_at LIMIT $1""", limit
            )
            return [{"id":r["id"],"deal_code":r["deal_code"],"opened_by":r["opened_by"],
                     "username":r["username"],"reason":r["reason"],"status":r["status"],
                     "created_at":r["created_at"].isoformat()} for r in rows]

    async def resolve_dispute(self, dispute_id: int, admin_id: int, resolution: str) -> None:
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM deal_disputes WHERE id=$1 FOR UPDATE", dispute_id)
                if not row or row["status"] != "open":
                    raise ValueError("Спор не найден или уже закрыт")
                await conn.execute(
                    """UPDATE deal_disputes SET status='resolved',resolution=$2,
                       resolved_by=$3,resolved_at=NOW() WHERE id=$1""",
                    dispute_id, resolution[:2000], admin_id
                )


wallet_service = WalletService()
