import pathlib
import random
import string
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_UP
import asyncpg
from tonutils.utils import Address
from app.config import settings


class Database:
    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        if not settings.DATABASE_URL:
            raise RuntimeError("DATABASE_URL is not configured")
        self.pool = await asyncpg.create_pool(
            dsn=settings.DATABASE_URL,
            min_size=2,
            max_size=10,
            command_timeout=30,
        )
        schema_path = pathlib.Path(__file__).resolve().parent.parent / "schema.sql"
        sql = schema_path.read_text(encoding="utf-8")
        async with self.pool.acquire() as conn:
            await conn.execute(sql)

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    async def upsert_user(
        self,
        user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        wallet_address: str | None = None,
    ) -> dict:
        assert self.pool is not None
        query = """
        INSERT INTO users (id, username, first_name, wallet_address)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (id) DO UPDATE SET
            username = COALESCE(EXCLUDED.username, users.username),
            first_name = COALESCE(EXCLUDED.first_name, users.first_name),
            wallet_address = COALESCE(EXCLUDED.wallet_address, users.wallet_address),
            updated_at = NOW()
        RETURNING *;
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(query, user_id, username, first_name, wallet_address)
            return dict(row)

    async def set_user_wallet(self, user_id: int, wallet_address: str) -> dict:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE users
                SET wallet_address = $2, updated_at = NOW()
                WHERE id = $1
                RETURNING *;
                """,
                user_id,
                wallet_address,
            )
            return dict(row) if row else {}

    def _generate_code(self) -> str:
        chars = string.ascii_uppercase + string.digits
        suffix = "".join(random.choices(chars, k=6))
        return f"SD-{suffix}"

    async def create_deal(
        self,
        creator_id: int,
        creator_role: str,
        creator_wallet: str,
        nft_info: dict,
        price_ton: Decimal,
        terms_note: str | None,
        ai_result: dict,
    ) -> dict:
        assert self.pool is not None
        amounts = settings.calculate_deal_amounts(price_ton)
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.STEP_TIMEOUT_MINUTES)

        seller_id = creator_id if creator_role == "seller" else None
        buyer_id = creator_id if creator_role == "buyer" else None
        seller_wallet = creator_wallet if creator_role == "seller" else None
        buyer_wallet = creator_wallet if creator_role == "buyer" else None

        async with self.pool.acquire() as conn:
            vip_tier = await conn.fetchval("SELECT vip_tier FROM users WHERE id=$1", creator_id) or "standard"
            vip_discount = {
                "silver": settings.VIP_SILVER_DISCOUNT_PERCENT,
                "gold": settings.VIP_GOLD_DISCOUNT_PERCENT,
                "platinum": settings.VIP_PLATINUM_DISCOUNT_PERCENT,
            }.get(vip_tier, Decimal("0"))
            if vip_discount > 0:
                amounts["fee_ton"] = (amounts["fee_ton"] * (Decimal("100") - vip_discount) / Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_UP)
                amounts["total_buyer_ton"] = (amounts["price_ton"] + amounts["fee_ton"] + amounts["gas_reserve_ton"]).quantize(Decimal("0.0001"))
            for _ in range(10):
                deal_code = self._generate_code()
                exists = await conn.fetchval("SELECT 1 FROM deals WHERE deal_code = $1", deal_code)
                if not exists:
                    break
            else:
                raise RuntimeError("Failed to generate unique deal_code")

            row = await conn.fetchrow(
                """
                INSERT INTO deals (
                    deal_code, creator_id, creator_role,
                    seller_id, buyer_id, seller_wallet, buyer_wallet,
                    nft_address, collection_address, nft_name, nft_collection_name,
                    nft_image, nft_verified,
                    price_ton, fee_ton, gas_reserve_ton, total_buyer_ton,
                    terms_note, ai_risk_score, ai_risk_level, ai_summary,
                    status, step_expires_at
                )
                VALUES (
                    $1, $2, $3,
                    $4, $5, $6, $7,
                    $8, $9, $10, $11,
                    $12, $13,
                    $14, $15, $16, $17,
                    $18, $19, $20, $21,
                    'created', $22
                )
                RETURNING *;
                """,
                deal_code,
                creator_id,
                creator_role,
                seller_id,
                buyer_id,
                seller_wallet,
                buyer_wallet,
                nft_info["nft_address"],
                nft_info.get("collection_address"),
                nft_info.get("nft_name", "TON NFT"),
                nft_info.get("collection_name"),
                nft_info.get("image"),
                bool(nft_info.get("verified", False)),
                amounts["price_ton"],
                amounts["fee_ton"],
                amounts["gas_reserve_ton"],
                amounts["total_buyer_ton"],
                terms_note,
                ai_result.get("risk_score", 50),
                ai_result.get("risk_level", "medium"),
                ai_result.get("summary", ""),
                expires_at,
            )
            return dict(row)

    async def get_deal(self, deal_code: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM deals WHERE deal_code = $1", deal_code.upper())
            return dict(row) if row else None

    async def list_user_deals(self, user_id: int, limit: int = 30) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM deals
                WHERE creator_id = $1 OR seller_id = $1 OR buyer_id = $1
                ORDER BY created_at DESC
                LIMIT $2;
                """,
                user_id,
                limit,
            )
            return [dict(r) for r in rows]

    async def join_deal(self, deal_code: str, user_id: int, wallet_address: str) -> dict:
        assert self.pool is not None
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.STEP_TIMEOUT_MINUTES)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM deals WHERE deal_code = $1 FOR UPDATE",
                    deal_code.upper(),
                )
                if not row:
                    raise ValueError("Сделка не найдена")
                deal = dict(row)
                if deal["status"] != "created":
                    return deal
                if deal["creator_id"] == user_id:
                    raise ValueError("Нельзя присоединиться к своей же сделке в роли второго участника")

                if deal["creator_role"] == "seller":
                    updated = await conn.fetchrow(
                        """
                        UPDATE deals
                        SET buyer_id = $2,
                            buyer_wallet = $3,
                            status = 'awaiting_nft',
                            step_expires_at = $4,
                            updated_at = NOW()
                        WHERE deal_code = $1
                        RETURNING *;
                        """,
                        deal["deal_code"],
                        user_id,
                        wallet_address,
                        expires_at,
                    )
                else:
                    updated = await conn.fetchrow(
                        """
                        UPDATE deals
                        SET seller_id = $2,
                            seller_wallet = $3,
                            status = 'awaiting_nft',
                            step_expires_at = $4,
                            updated_at = NOW()
                        WHERE deal_code = $1
                        RETURNING *;
                        """,
                        deal["deal_code"],
                        user_id,
                        wallet_address,
                        expires_at,
                    )
                return dict(updated)

    async def is_tx_processed(self, tx_hash: str) -> bool:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            val = await conn.fetchval("SELECT 1 FROM transactions_log WHERE tx_hash = $1", tx_hash)
            return bool(val)

    async def record_tx(
        self,
        conn: asyncpg.Connection,
        tx_hash: str,
        deal_code: str,
        direction: str,
        amount_ton: Decimal | None = None,
        details: str | None = None,
    ) -> None:
        await conn.execute(
            """
            INSERT INTO transactions_log (tx_hash, deal_code, direction, amount_ton, details)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (tx_hash) DO NOTHING;
            """,
            tx_hash,
            deal_code,
            direction,
            amount_ton,
            details,
        )

    async def confirm_nft_deposit(self, nft_address: str, sender_wallet: str, tx_hash: str) -> dict | None:
        assert self.pool is not None
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.STEP_TIMEOUT_MINUTES)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                exists = await conn.fetchval("SELECT 1 FROM transactions_log WHERE tx_hash = $1", tx_hash)
                if exists:
                    return None

                rows = await conn.fetch(
                    """
                    SELECT * FROM deals
                    WHERE nft_address = $1 AND status = 'awaiting_nft'
                    ORDER BY created_at DESC
                    FOR UPDATE;
                    """,
                    nft_address,
                )
                try:
                    sender_raw = Address(sender_wallet).to_str(False)
                except Exception:
                    return None
                row = None
                for candidate in rows:
                    try:
                        seller_raw = Address(candidate["seller_wallet"]).to_str(False)
                    except Exception:
                        continue
                    if seller_raw == sender_raw:
                        row = candidate
                        break
                if not row:
                    return None

                deal = dict(row)
                await self.record_tx(conn, tx_hash, deal["deal_code"], "nft_in", None, nft_address)
                updated = await conn.fetchrow(
                    """
                    UPDATE deals
                    SET status = 'nft_deposited',
                        nft_deposit_tx = $2,
                        step_expires_at = $3,
                        updated_at = NOW()
                    WHERE deal_code = $1 AND status = 'paid'
                    RETURNING *;
                    """,
                    deal["deal_code"],
                    tx_hash,
                    expires_at,
                )
                return dict(updated)

    async def mark_deal_paid(self, deal_code: str, tx_hash: str, received_ton: Decimal) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                exists = await conn.fetchval("SELECT 1 FROM transactions_log WHERE tx_hash = $1", tx_hash)
                if exists:
                    return None

                row = await conn.fetchrow(
                    "SELECT * FROM deals WHERE deal_code = $1 FOR UPDATE",
                    deal_code.upper(),
                )
                if not row:
                    return None
                deal = dict(row)
                if deal["status"] != "nft_deposited":
                    return None

                required = Decimal(str(deal["total_buyer_ton"])) - Decimal("0.005")
                if received_ton < required:
                    return None

                await self.record_tx(conn, tx_hash, deal["deal_code"], "ton_in", received_ton, "Buyer payment")
                updated = await conn.fetchrow(
                    """
                    UPDATE deals
                    SET status = 'paid',
                        payment_tx = $2,
                        updated_at = NOW()
                    WHERE deal_code = $1
                    RETURNING *;
                    """,
                    deal["deal_code"],
                    tx_hash,
                )
                return dict(updated)

    async def complete_deal_payouts(
        self,
        deal_code: str,
        nft_payout_tx: str,
        ton_payout_tx: str,
        fee_payout_tx: str,
    ) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                updated = await conn.fetchrow(
                    """
                    UPDATE deals
                    SET status = 'completed',
                        nft_payout_tx = $2,
                        ton_payout_tx = $3,
                        fee_payout_tx = $4,
                        updated_at = NOW()
                    WHERE deal_code = $1 AND status = 'paid'
                    RETURNING *;
                    """,
                    deal_code,
                    nft_payout_tx,
                    ton_payout_tx,
                    fee_payout_tx,
                )
                if not updated:
                    return None
                deal = dict(updated)
                for uid in (deal.get("seller_id"), deal.get("buyer_id")):
                    if uid:
                        await conn.execute(
                            "UPDATE users SET deals_completed = deals_completed + 1 WHERE id = $1",
                            uid,
                        )
                        referrer_id = await conn.fetchval("SELECT referred_by FROM users WHERE id=$1", uid)
                        if referrer_id and referrer_id != uid:
                            reward = (Decimal(str(deal["fee_ton"])) * settings.WALLET_REFERRAL_REWARD_PERCENT / Decimal("100")).quantize(Decimal("0.000000001"))
                            if reward > 0:
                                await conn.execute("INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", referrer_id)
                                inserted = await conn.fetchval(
                                    """INSERT INTO referral_rewards(referrer_id,referred_id,deal_code,amount_ton)
                                       VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING id""",
                                    referrer_id, uid, deal_code, reward
                                )
                                if inserted:
                                    await conn.execute("UPDATE wallet_accounts SET available_ton=available_ton+$2,updated_at=NOW() WHERE user_id=$1", referrer_id, reward)
                                    await conn.execute(
                                        """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,idempotency_key,reference_type,reference_id)
                                           VALUES($1,'referral_reward',$2,$3,'deal',$4)""",
                                        referrer_id, reward, f"referral-reward:{uid}:{deal_code}", deal_code
                                    )
                return deal

    async def cancel_or_expire_deals(self) -> list[dict]:
        assert self.pool is not None
        changed: list[dict] = []
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                rows_cancel = await conn.fetch(
                    """
                    UPDATE deals
                    SET status = 'cancelled', updated_at = NOW()
                    WHERE status IN ('created', 'awaiting_nft')
                      AND step_expires_at IS NOT NULL
                      AND step_expires_at < NOW()
                    RETURNING *;
                    """
                )
                changed.extend(dict(r) for r in rows_cancel)

                rows_return = await conn.fetch(
                    """
                    UPDATE deals
                    SET status = 'awaiting_nft_return', updated_at = NOW()
                    WHERE status = 'nft_deposited'
                      AND step_expires_at IS NOT NULL
                      AND step_expires_at < NOW()
                    RETURNING *;
                    """
                )
                changed.extend(dict(r) for r in rows_return)
        return changed

    async def mark_nft_returned(self, deal_code: str, refund_tx: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE deals
                SET status = 'refunded',
                    refund_tx = $2,
                    updated_at = NOW()
                WHERE deal_code = $1
                  AND status IN ('nft_deposited', 'awaiting_nft_return')
                RETURNING *;
                """,
                deal_code.upper(),
                refund_tx,
            )
            return dict(row) if row else None

    async def cancel_deal_by_user(self, deal_code: str, user_id: int) -> dict:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM deals WHERE deal_code = $1 FOR UPDATE",
                    deal_code.upper(),
                )
                if not row:
                    raise ValueError("Сделка не найдена")
                deal = dict(row)
                if user_id not in (deal["creator_id"], deal.get("seller_id"), deal.get("buyer_id")):
                    raise ValueError("Нет доступа к сделке")
                if deal["status"] in ("created", "awaiting_nft"):
                    updated = await conn.fetchrow(
                        """
                        UPDATE deals
                        SET status = 'cancelled', updated_at = NOW()
                        WHERE deal_code = $1
                        RETURNING *;
                        """,
                        deal["deal_code"],
                    )
                    return dict(updated)
                raise ValueError("На текущем этапе простая отмена недоступна — используйте возврат NFT")

    async def add_deal_message(
        self, deal_code: str, sender_id: int | None, sender_role: str, message: str
    ) -> dict:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO deal_messages (deal_code, sender_id, sender_role, message)
                VALUES ($1, $2, $3, $4)
                RETURNING *;
                """,
                deal_code.upper(),
                sender_id,
                sender_role,
                message,
            )
            return dict(row)

    async def get_deal_messages(self, deal_code: str, limit: int = 30) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM deal_messages
                WHERE deal_code = $1
                ORDER BY created_at ASC
                LIMIT $2;
                """,
                deal_code.upper(),
                limit,
            )
            return [dict(r) for r in rows]


db = Database()
