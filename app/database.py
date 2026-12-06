import json
import pathlib
import re
import random
import string
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import asyncpg
from tonutils.utils import Address
from app.config import settings
from app.ton_service import normalize_ton_hash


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
            statement_cache_size=0,
        )
        schema_path = pathlib.Path(__file__).resolve().parent.parent / "schema.sql"
        sql = schema_path.read_text(encoding="utf-8")
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # Serialize idempotent schema bootstrap when multiple instances start together.
                await conn.fetchval("SELECT pg_advisory_xact_lock(734829104)")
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
            wallet_address = CASE
                WHEN EXCLUDED.wallet_address IS NOT NULL
                     AND EXCLUDED.wallet_address IS DISTINCT FROM users.wallet_address
                THEN EXCLUDED.wallet_address ELSE users.wallet_address END,
            wallet_verified = CASE
                WHEN EXCLUDED.wallet_address IS NOT NULL
                     AND EXCLUDED.wallet_address IS DISTINCT FROM users.wallet_address
                THEN FALSE ELSE users.wallet_verified END,
            updated_at = NOW()
        RETURNING *;
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(query, user_id, username, first_name, wallet_address)
            return dict(row)

    async def get_user_wallet(self, user_id: int) -> str | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT wallet_address FROM users WHERE id=$1 AND wallet_verified=TRUE", user_id)

    async def create_wallet_proof_challenge(self, user_id: int, payload: str, domain: str) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "DELETE FROM wallet_proof_challenges WHERE expires_at < NOW() - INTERVAL '1 day'"
                )
                await conn.execute(
                    """
                    INSERT INTO wallet_proof_challenges(user_id, payload, domain, expires_at)
                    VALUES($1, $2, $3, NOW() + INTERVAL '5 minutes')
                    """,
                    user_id, payload, domain,
                )

    async def get_wallet_proof_challenge(self, user_id: int, payload: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM wallet_proof_challenges
                WHERE user_id=$1 AND payload=$2
                  AND consumed_at IS NULL AND expires_at > NOW()
                """,
                user_id, payload,
            )
            return dict(row) if row else None

    async def consume_wallet_proof_challenge(self, user_id: int, payload: str) -> bool:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE wallet_proof_challenges SET consumed_at=NOW()
                WHERE user_id=$1 AND payload=$2
                  AND consumed_at IS NULL AND expires_at > NOW()
                """,
                user_id, payload,
            )
            return result.endswith(" 1")

    async def set_user_wallet(self, user_id: int, wallet_address: str) -> dict:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE users
                SET wallet_address = $2, wallet_verified = TRUE, updated_at = NOW()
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
                amounts["fee_ton"] = (
                    amounts["fee_ton"] * (Decimal("100") - vip_discount) / Decimal("100")
                ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                amounts["total_buyer_ton"] = (
                    amounts["price_ton"] + amounts["fee_ton"] + amounts["gas_reserve_ton"]
                ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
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

    async def get_deal_review_context(self, deal_code: str, user_id: int) -> dict | None:
        """Return the counterpart and any existing review for a completed participant deal."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT d.status,
                       CASE WHEN d.seller_id=$2 THEN d.buyer_id ELSE d.seller_id END AS reviewee_id,
                       u.username AS reviewee_username,
                       u.first_name AS reviewee_first_name,
                       own.rating AS own_rating,
                       own.comment AS own_comment,
                       COALESCE(stats.review_count,0) AS review_count,
                       stats.average_rating
                FROM deals d
                LEFT JOIN users u ON u.id = CASE WHEN d.seller_id=$2 THEN d.buyer_id ELSE d.seller_id END
                LEFT JOIN deal_reviews own ON own.deal_code=d.deal_code AND own.reviewer_id=$2
                LEFT JOIN LATERAL (
                    SELECT COUNT(*)::int AS review_count, ROUND(AVG(rating)::numeric,2) AS average_rating
                    FROM deal_reviews WHERE reviewee_id=CASE WHEN d.seller_id=$2 THEN d.buyer_id ELSE d.seller_id END
                ) stats ON TRUE
                WHERE d.deal_code=$1 AND d.status='completed'
                  AND $2 IN (d.seller_id,d.buyer_id)
                """,
                deal_code.upper(), user_id,
            )
            return dict(row) if row else None

    async def create_deal_review(
        self, deal_code: str, reviewer_id: int, rating: int, comment: str
    ) -> dict:
        """Record one review for the other participant, and only after completed settlement."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                deal = await conn.fetchrow(
                    "SELECT status,seller_id,buyer_id FROM deals WHERE deal_code=$1 FOR UPDATE",
                    deal_code.upper(),
                )
                if not deal:
                    raise ValueError("Сделка не найдена")
                if deal["status"] != "completed":
                    raise ValueError("Оставить отзыв можно только после завершения сделки")
                if reviewer_id == deal["seller_id"]:
                    reviewee_id = deal["buyer_id"]
                elif reviewer_id == deal["buyer_id"]:
                    reviewee_id = deal["seller_id"]
                else:
                    raise ValueError("Оставить отзыв могут только участники сделки")
                if reviewee_id is None or reviewee_id == reviewer_id:
                    raise ValueError("Для этой сделки нет второго участника")
                inserted = await conn.fetchrow(
                    """
                    INSERT INTO deal_reviews(deal_code,reviewer_id,reviewee_id,rating,comment)
                    VALUES($1,$2,$3,$4,$5)
                    ON CONFLICT(deal_code,reviewer_id) DO NOTHING
                    RETURNING id,rating,comment,created_at
                    """,
                    deal_code.upper(), reviewer_id, reviewee_id, rating, comment.strip(),
                )
                if not inserted:
                    raise ValueError("Вы уже оставили отзыв по этой сделке")
                stats = await conn.fetchrow(
                    """SELECT COUNT(*)::int AS review_count,
                              ROUND(AVG(rating)::numeric,2) AS average_rating
                       FROM deal_reviews WHERE reviewee_id=$1""",
                    reviewee_id,
                )
                return {
                    "review": dict(inserted),
                    "reviewee_id": reviewee_id,
                    "review_count": stats["review_count"],
                    "average_rating": str(stats["average_rating"]) if stats["average_rating"] is not None else None,
                }

    async def get_user_reputation(self, user_id: int) -> dict:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT COUNT(*)::int AS review_count,
                          ROUND(AVG(rating)::numeric,2) AS average_rating
                   FROM deal_reviews WHERE reviewee_id=$1""",
                user_id,
            )
            reviews = await conn.fetch(
                """SELECT r.deal_code,r.rating,r.comment,r.created_at,
                          COALESCE(NULLIF(u.username,''),NULLIF(u.first_name,''),'Пользователь') AS reviewer_name
                   FROM deal_reviews r
                   JOIN users u ON u.id=r.reviewer_id
                   WHERE r.reviewee_id=$1
                   ORDER BY r.created_at DESC,r.id DESC
                   LIMIT 10""",
                user_id,
            )
            return {
                "review_count": row["review_count"],
                "average_rating": str(row["average_rating"]) if row["average_rating"] is not None else None,
                "reviews": [
                    {
                        "deal_code": item["deal_code"],
                        "rating": item["rating"],
                        "comment": item["comment"],
                        "created_at": item["created_at"].isoformat(),
                        "reviewer_name": item["reviewer_name"],
                    }
                    for item in reviews
                ],
            }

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
                updated = await conn.fetchrow(
                    """
                    UPDATE deals
                    SET status = 'nft_deposited',
                        nft_deposit_tx = $2,
                        step_expires_at = $3,
                        updated_at = NOW()
                    WHERE deal_code = $1 AND status = 'awaiting_nft'
                    RETURNING *;
                    """,
                    deal["deal_code"],
                    tx_hash,
                    expires_at,
                )
                if not updated:
                    return None
                await self.record_tx(conn, tx_hash, deal["deal_code"], "nft_in", None, nft_address)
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
                        payout_state = 'pending',
                        updated_at = NOW()
                    WHERE deal_code = $1
                    RETURNING *;
                    """,
                    deal["deal_code"],
                    tx_hash,
                )
                return dict(updated)

    async def claim_chain_payout(self, deal_code: str) -> dict | None:
        """Atomically claim a chain payout; uncertain sends must be reconciled, never retried blindly."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE deals SET payout_state = 'sending', payout_error = NULL, updated_at = NOW()
                WHERE deal_code = $1 AND status = 'paid' AND payment_source = 'chain'
                  AND payout_state = 'pending'
                RETURNING *;
                """,
                deal_code.upper(),
            )
            return dict(row) if row else None

    async def record_chain_payout_step(self, deal_code: str, step: str, tx_hash: str) -> None:
        """Persist payout hashes in strict NFT -> seller -> fee order."""
        transitions = {
            "nft": ("nft_payout_tx", "nft_sent", "sending"),
            "seller": ("ton_payout_tx", "seller_paid", "nft_sent"),
            "fee": ("fee_payout_tx", "fee_paid", "seller_paid"),
        }
        if step not in transitions:
            raise ValueError("Unknown chain payout step")
        if not isinstance(tx_hash, str) or not tx_hash.strip():
            raise ValueError("Payout transaction reference is required")

        column, next_state, expected_state = transitions[step]
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            updated = await conn.fetchrow(
                f"UPDATE deals SET {column} = $2, payout_state = $3, updated_at = NOW() "
                "WHERE deal_code = $1 AND status = 'paid' AND payment_source = 'chain' "
                "AND payout_state = $4 RETURNING deal_code",
                deal_code.upper(), tx_hash.strip(), next_state, expected_state,
            )
            if not updated:
                raise RuntimeError(
                    f"Cannot persist {step} payout step for {deal_code}: unexpected payout state"
                )

    async def record_chain_payout_receipt(
        self, deal_code: str, step: str, receipt_hash: str
    ) -> None:
        """Persist recipient-side finalized evidence separately from the sender submission hash."""
        columns = {
            "nft": "nft_payout_receipt_tx",
            "seller": "ton_payout_receipt_tx",
            "fee": "fee_payout_receipt_tx",
        }
        if step not in columns or not isinstance(receipt_hash, str) or not receipt_hash.strip():
            raise ValueError("Invalid chain payout receipt")
        column = columns[step]
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                f"UPDATE deals SET {column}=$2, updated_at=NOW() "
                "WHERE deal_code=$1 AND status='paid' AND payment_source='chain' "
                "AND payout_state IN ('nft_sent','seller_paid','fee_paid','manual_review')",
                deal_code.upper(), receipt_hash.strip(),
            )
            if not result.endswith(" 1"):
                raise RuntimeError(f"Cannot persist {step} recipient receipt for {deal_code}")

    async def mark_chain_payout_manual_review(self, deal_code: str, error: str) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE deals SET payout_state = 'manual_review', payout_error = $2, updated_at = NOW()
                WHERE deal_code = $1 AND status = 'paid' AND payment_source = 'chain'
                  AND payout_state IN ('sending', 'nft_sent', 'seller_paid', 'fee_paid');
                """,
                deal_code.upper(), error[:1000],
            )

    async def mark_stale_chain_payouts_for_review(self, stale_minutes: int = 5) -> int:
        """Quarantine interrupted broadcasts; never auto-retry a transaction with an unknown outcome."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE deals
                SET payout_state='manual_review',
                    payout_error=COALESCE(payout_error, 'Worker stopped during an in-flight chain payout; reconcile on-chain before any retry'),
                    updated_at=NOW()
                WHERE status='paid' AND payment_source='chain'
                  AND payout_state IN ('sending','nft_sent','seller_paid','fee_paid')
                  AND updated_at < NOW() - ($1 * INTERVAL '1 minute')
                """,
                max(1, min(int(stale_minutes), 60)),
            )
            return int(result.rsplit(" ", 1)[-1])


    async def list_chain_payouts_for_review(self, limit: int = 100) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT deal_code, buyer_wallet, seller_wallet, nft_address, price_ton, fee_ton,
                       payout_state, payout_error, nft_payout_tx, ton_payout_tx, fee_payout_tx,
                       nft_payout_receipt_tx, ton_payout_receipt_tx, fee_payout_receipt_tx, updated_at
                FROM deals
                WHERE status = 'paid' AND payment_source = 'chain'
                  AND payout_state IN ('pending', 'sending', 'nft_sent', 'seller_paid', 'fee_paid', 'manual_review')
                ORDER BY updated_at ASC LIMIT $1;
                """,
                limit,
            )
            return [dict(row) for row in rows]

    async def complete_deal_payouts(
        self,
        deal_code: str,
        nft_payout_tx: str,
        ton_payout_tx: str,
        fee_payout_tx: str,
    ) -> dict | None:
        """Finalize only when every ordered payout step is durably recorded."""
        if not nft_payout_tx or not ton_payout_tx or not fee_payout_tx:
            raise ValueError("All payout steps must have a transaction reference or explicit skipped marker")
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                updated = await conn.fetchrow(
                    """
                    UPDATE deals
                    SET status = 'completed',
                        payout_state = 'completed',
                        payout_error = NULL,
                        updated_at = NOW()
                    WHERE deal_code = $1
                      AND status = 'paid'
                      AND payment_source = 'chain'
                      AND payout_state = 'fee_paid'
                      AND nft_payout_tx = $2
                      AND ton_payout_tx = $3
                      AND fee_payout_tx = $4
                      AND NULLIF(nft_payout_tx, '') IS NOT NULL
                      AND NULLIF(ton_payout_tx, '') IS NOT NULL
                      AND (fee_payout_tx = 'skipped' OR NULLIF(fee_payout_tx, '') IS NOT NULL)
                      AND NULLIF(nft_payout_receipt_tx, '') IS NOT NULL
                      AND NULLIF(ton_payout_receipt_tx, '') IS NOT NULL
                      AND (
                        (fee_payout_tx = 'skipped' AND fee_payout_receipt_tx = 'skipped')
                        OR (fee_payout_tx <> 'skipped' AND NULLIF(fee_payout_receipt_tx, '') IS NOT NULL)
                      )
                    RETURNING *;
                    """,
                    deal_code.upper(),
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
                return deal


    async def admin_complete_chain_payout_reconciliation(
        self, deal_code: str, nft_receipt: str, seller_receipt: str,
        fee_receipt: str, admin_id: int
    ) -> dict | None:
        """Atomically settle a quarantined payout from independently verified recipient receipts."""
        if not all(isinstance(value, str) and value.strip() for value in (
            nft_receipt, seller_receipt, fee_receipt
        )):
            raise ValueError("All required recipient receipts must be verified")
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE""",
                    deal_code.upper(),
                )
                if not row:
                    return None
                deal = dict(row)
                if (
                    deal.get("status") != "paid"
                    or deal.get("payment_source") != "chain"
                    or deal.get("payout_state") not in (
                        "sending", "nft_sent", "seller_paid", "fee_paid", "manual_review"
                    )
                ):
                    return None
                fee_amount = Decimal(str(deal["fee_ton"]))
                if fee_amount > 0 and fee_receipt == "skipped":
                    raise ValueError("Fee receipt is required for a fee-bearing payout")
                if fee_amount == 0 and fee_receipt != "skipped":
                    raise ValueError("Zero-fee payout must use the skipped fee receipt marker")
                updated = await conn.fetchrow(
                    """
                    UPDATE deals SET
                        nft_payout_receipt_tx=$2,
                        ton_payout_receipt_tx=$3,
                        fee_payout_receipt_tx=$4,
                        nft_payout_tx=COALESCE(NULLIF(nft_payout_tx, ''), $2),
                        ton_payout_tx=COALESCE(NULLIF(ton_payout_tx, ''), $3),
                        fee_payout_tx=CASE
                            WHEN fee_ton=0 THEN 'skipped'
                            ELSE COALESCE(NULLIF(fee_payout_tx, ''), $4)
                        END,
                        status='completed', payout_state='completed',
                        payout_error=NULL, payout_reviewed_by=$5, updated_at=NOW()
                    WHERE deal_code=$1 AND status='paid' AND payment_source='chain'
                    RETURNING *;
                    """,
                    deal_code.upper(), nft_receipt.strip(), seller_receipt.strip(),
                    fee_receipt.strip(), admin_id,
                )
                if not updated:
                    return None
                result = dict(updated)
                for user_id in (result.get("seller_id"), result.get("buyer_id")):
                    if user_id:
                        await conn.execute(
                            "UPDATE users SET deals_completed=deals_completed+1 WHERE id=$1",
                            user_id,
                        )
                await conn.execute(
                    "INSERT INTO users(id) VALUES($1) ON CONFLICT(id) DO NOTHING",
                    admin_id,
                )
                await conn.execute(
                    """INSERT INTO admin_audit_log(
                           admin_user_id, action, target_type, target_id, details
                       ) VALUES($1, 'chain_payout_reconcile', 'deal', $2,
                                jsonb_build_object('reason', $3::text))""",
                    admin_id, deal_code.upper(),
                    f"NFT receipt={nft_receipt}; seller receipt={seller_receipt}; fee receipt={fee_receipt}",
                )
                return result

    async def reserve_wallet_deal_payment(self, deal_code: str, buyer_id: int) -> dict:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE", deal_code.upper())
                if not row:
                    raise ValueError("Сделка не найдена")
                deal = dict(row)
                if deal.get("buyer_id") != buyer_id:
                    raise ValueError("Оплатить из баланса может только покупатель")
                if deal["status"] != "nft_deposited":
                    raise ValueError("Сделка пока не готова к оплате")
                await conn.execute("INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", buyer_id)
                account = await conn.fetchrow("SELECT * FROM wallet_accounts WHERE user_id=$1 FOR UPDATE", buyer_id)
                amount = Decimal(str(deal["total_buyer_ton"]))
                if account["available_ton"] < amount:
                    raise ValueError("Недостаточно доступного баланса кошелька")
                await conn.execute(
                    "UPDATE wallet_accounts SET available_ton=available_ton-$2,locked_ton=locked_ton+$2,updated_at=NOW() WHERE user_id=$1",
                    buyer_id, amount
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id)
                       VALUES($1,'deal_payment_hold',$2,$3,$4,'deal',$5)""",
                    buyer_id, -amount, amount, f"deal-wallet-hold:{deal_code.upper()}", deal_code.upper()
                )
                updated = await conn.fetchrow(
                    """UPDATE deals SET status='paid',payment_source='wallet',
                       payment_tx=$2,payout_state='pending',updated_at=NOW()
                       WHERE deal_code=$1 AND status='nft_deposited' RETURNING *""",
                    deal_code.upper(), f"wallet:{deal_code.upper()}"
                )
                if not updated:
                    raise ValueError("Не удалось зарезервировать оплату")
                return dict(updated)

    async def list_wallet_payout_jobs(self, limit: int = 20) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT * FROM deals WHERE status='paid' AND payment_source='wallet'
                   AND payout_state IN ('pending','nft_sent') ORDER BY updated_at LIMIT $1""", limit
            )
            return [dict(row) for row in rows]

    async def claim_wallet_nft_payout(self, deal_code: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE deals SET payout_state='nft_sending',updated_at=NOW()
                   WHERE deal_code=$1 AND status='paid' AND payment_source='wallet'
                     AND payout_state='pending' RETURNING *""", deal_code.upper()
            )
            return dict(row) if row else None

    async def mark_wallet_nft_sent(self, deal_code: str, tx_hash: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE deals SET nft_payout_receipt_tx=$2,payout_state='nft_sent',updated_at=NOW()
                   WHERE deal_code=$1 AND status='paid' AND payment_source='wallet'
                     AND payout_state='nft_sending' RETURNING *""", deal_code.upper(), tx_hash
            )
            return dict(row) if row else None

    async def record_wallet_nft_submission(self, deal_code: str, tx_hash: str) -> None:
        """Persist the broadcast identifier before any follow-up chain verification."""
        if not tx_hash or len(tx_hash.strip()) < 16:
            raise ValueError("Invalid TON NFT payout transaction hash")
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE deals SET nft_payout_tx=$2,updated_at=NOW()
                   WHERE deal_code=$1 AND status='paid' AND payment_source='wallet'
                     AND payout_state='nft_sending' AND nft_payout_tx IS NULL""",
                deal_code.upper(), tx_hash.strip(),
            )
            if not result.endswith(" 1"):
                raise ValueError("Wallet NFT payout is no longer sending or already has a submission hash")

    async def mark_wallet_payout_manual_review(self, deal_code: str, error: str) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE deals SET payout_state='manual_review',payout_error=$2,
                   updated_at=NOW() WHERE deal_code=$1 AND status='paid' AND payment_source='wallet'
                     AND payout_state='nft_sending'""",
                deal_code.upper(), error[:1000]
            )

    async def mark_stale_wallet_payouts_for_review(self, stale_minutes: int = 5) -> int:
        """Quarantine interrupted internal-wallet NFT broadcasts instead of retrying them."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE deals
                SET payout_state='manual_review',
                    payout_error=COALESCE(
                        payout_error,
                        CASE
                            WHEN NULLIF(nft_payout_tx, '') IS NULL
                            THEN 'Worker stopped during internal-wallet NFT payout; reconcile chain ownership before any retry'
                            ELSE 'Worker stopped after internal-wallet NFT submission; reconcile transaction: ' || nft_payout_tx
                        END
                    ),
                    updated_at=NOW()
                WHERE status='paid' AND payment_source='wallet'
                  AND payout_state='nft_sending'
                  AND updated_at < NOW() - ($1 * INTERVAL '1 minute')
                """,
                max(1, min(int(stale_minutes), 60)),
            )
            return int(result.rsplit(" ", 1)[-1])


    async def settle_wallet_deal(self, deal_code: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE", deal_code.upper())
                if not row:
                    return None
                deal = dict(row)
                if deal["status"] != "paid" or deal.get("payment_source") != "wallet" or deal.get("payout_state") != "nft_sent":
                    return None
                buyer_id, seller_id = deal.get("buyer_id"), deal.get("seller_id")
                if not buyer_id or not seller_id:
                    raise RuntimeError("Internal escrow deal has no buyer or seller")
                total = Decimal(str(deal["total_buyer_ton"]))
                price = Decimal(str(deal["price_ton"]))
                fee = Decimal(str(deal["fee_ton"]))
                gas = Decimal(str(deal["gas_reserve_ton"]))
                await conn.execute("INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", seller_id)
                await conn.execute(
                    "UPDATE wallet_accounts SET locked_ton=locked_ton-$2,updated_at=NOW() WHERE user_id=$1",
                    buyer_id, total
                )
                await conn.execute(
                    "UPDATE wallet_accounts SET available_ton=available_ton+$2,updated_at=NOW() WHERE user_id=$1",
                    seller_id, price
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,locked_delta,idempotency_key,reference_type,reference_id)
                       VALUES($1,'deal_payment_settled',$2,$3,'deal',$4)""",
                    buyer_id, -total, f"deal-wallet-settle-buyer:{deal_code.upper()}", deal_code.upper()
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,idempotency_key,reference_type,reference_id)
                       VALUES($1,'deal_sale_credit',$2,$3,'deal',$4)""",
                    seller_id, price, f"deal-wallet-settle-seller:{deal_code.upper()}", deal_code.upper()
                )
                platform_amount = fee + gas
                await conn.execute(
                    "UPDATE wallet_platform_account SET balance_ton=balance_ton+$1 WHERE id=1",
                    platform_amount
                )
                await conn.execute(
                    """INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
                       VALUES('deal_fee_and_gas',$1,$2,$3)""",
                    platform_amount, deal_code.upper(), f"platform-deal-settlement:{deal_code.upper()}"
                )
                updated = await conn.fetchrow(
                    """UPDATE deals SET status='completed',payout_state='completed',
                       ton_payout_tx='internal-ledger',fee_payout_tx='internal-ledger',
                       updated_at=NOW() WHERE deal_code=$1 AND status='paid' AND payout_state='nft_sent'
                       RETURNING *""", deal_code.upper()
                )
                if not updated:
                    raise RuntimeError("Could not finalize internal wallet deal")
                for uid in (seller_id, buyer_id):
                    await conn.execute("UPDATE users SET deals_completed=deals_completed+1 WHERE id=$1", uid)
                    referrer_id = await conn.fetchval("SELECT referred_by FROM users WHERE id=$1", uid)
                    if referrer_id and referrer_id != uid:
                        reward = (fee * settings.WALLET_REFERRAL_REWARD_PERCENT / Decimal("100")).quantize(Decimal("0.000000001"))
                        if reward > 0:
                            await conn.execute("INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING", referrer_id)
                            inserted = await conn.fetchval(
                                """INSERT INTO referral_rewards(referrer_id,referred_id,deal_code,amount_ton)
                                   VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING id""",
                                referrer_id, uid, deal_code.upper(), reward
                            )
                            if inserted:
                                await conn.execute("UPDATE wallet_accounts SET available_ton=available_ton+$2,updated_at=NOW() WHERE user_id=$1", referrer_id, reward)
                                await conn.execute("UPDATE wallet_platform_account SET balance_ton=balance_ton-$1 WHERE id=1", reward)
                                await conn.execute(
                                    """INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
                                       VALUES('referral_reward',$1,$2,$3)""",
                                    -reward, deal_code.upper(),
                                    f"platform-referral-reward:{uid}:{deal_code.upper()}",
                                )
                                await conn.execute(
                                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,idempotency_key,reference_type,reference_id)
                                       VALUES($1,'referral_reward',$2,$3,'deal',$4)""",
                                    referrer_id, reward, f"referral-reward:{uid}:{deal_code.upper()}", deal_code.upper()
                                )
                return dict(updated)


    async def admin_wallet_payouts(self, limit: int = 100) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT deal_code,buyer_id,seller_id,nft_address,buyer_wallet,price_ton,total_buyer_ton,
                          nft_payout_tx,payout_state,payout_error,updated_at
                   FROM deals WHERE payment_source='wallet' AND status='paid'
                     AND payout_state IN ('nft_sending','manual_review')
                   ORDER BY updated_at LIMIT $1""", limit
            )
            return [{
                "deal_code":r["deal_code"],"buyer_id":r["buyer_id"],"seller_id":r["seller_id"],
                "nft_address":r["nft_address"],"buyer_wallet":r["buyer_wallet"],
                "price_ton":str(r["price_ton"]),"total_buyer_ton":str(r["total_buyer_ton"]),
                "nft_payout_tx":r["nft_payout_tx"],"payout_state":r["payout_state"],"payout_error":r["payout_error"],
                "updated_at":r["updated_at"].isoformat()
            } for r in rows]

    async def admin_confirm_wallet_nft_sent(self, deal_code: str, tx_hash: str, admin_id: int) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE deals SET nft_payout_tx=COALESCE(NULLIF(nft_payout_tx, ''), $2),nft_payout_receipt_tx=$2,payout_state='nft_sent',
                   payout_reviewed_by=$3,payout_error=NULL,updated_at=NOW()
                   WHERE deal_code=$1 AND status='paid' AND payment_source='wallet'
                     AND payout_state IN ('nft_sending','manual_review')
                   RETURNING deal_code""", deal_code.upper(), tx_hash, admin_id
            )
            if not row:
                raise ValueError("Сделка не найдена или не ожидает ручной сверки")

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

    async def claim_nft_refund(self, deal_code: str, seller_id: int) -> dict | None:
        """Atomically claim a refund so concurrent requests cannot send the NFT twice."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE deals SET status = 'refund_processing', updated_at = NOW()
                WHERE deal_code = $1 AND seller_id = $2
                  AND status IN ('nft_deposited', 'awaiting_nft_return')
                RETURNING *;
                """,
                deal_code.upper(), seller_id,
            )
            return dict(row) if row else None

    async def mark_refund_manual_review(self, deal_code: str, error: str) -> None:
        """Do not make an ambiguous blockchain send retryable automatically."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE deals SET status = 'refund_review', payout_error = $2, updated_at = NOW()
                WHERE deal_code = $1 AND status = 'refund_processing';
                """,
                deal_code.upper(), error[:1000],
            )

    async def mark_stale_nft_refunds_for_review(self, stale_minutes: int = 5) -> int:
        """Quarantine refunds interrupted during a possible NFT broadcast; never requeue them."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE deals
                SET status='refund_review',
                    payout_error=COALESCE(
                        payout_error,
                        CASE
                            WHEN NULLIF(refund_tx, '') IS NULL
                            THEN 'Worker stopped during NFT refund; reconcile escrow and seller ownership before any retry'
                            ELSE 'Worker stopped after NFT refund submission; reconcile transaction: ' || refund_tx
                        END
                    ),
                    updated_at=NOW()
                WHERE status='refund_processing'
                  AND updated_at < NOW() - ($1 * INTERVAL '1 minute')
                """,
                max(1, min(int(stale_minutes), 60)),
            )
            return int(result.rsplit(" ", 1)[-1])


    async def list_refunds_for_review(self, limit: int = 100) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT deal_code, seller_wallet, nft_address, status, refund_tx, refund_receipt_tx, payout_error, updated_at
                FROM deals WHERE status IN ('refund_requested', 'refund_processing', 'refund_review')
                ORDER BY updated_at ASC LIMIT $1;
                """,
                limit,
            )
            return [dict(row) for row in rows]

    async def mark_nft_returned(
        self, deal_code: str, refund_tx: str, receipt_hash: str | None = None
    ) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE deals SET status = 'refunded', refund_tx = $2,
                    refund_receipt_tx = $3, payout_error = NULL, updated_at = NOW()
                WHERE deal_code = $1 AND status = 'refund_processing'
                RETURNING *;
                """,
                deal_code.upper(), refund_tx, receipt_hash,
            )
            return dict(row) if row else None

    async def admin_reconcile_nft_refund(
        self, deal_code: str, receipt_hash: str, admin_id: int
    ) -> dict | None:
        """Finalize a quarantined refund only after the caller verifies a recipient-side receipt."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    UPDATE deals SET status='refunded', refund_receipt_tx=$2,
                        payout_reviewed_by=$3, payout_error=NULL, updated_at=NOW()
                    WHERE deal_code=$1 AND status='refund_review'
                      AND NULLIF(seller_wallet, '') IS NOT NULL
                      AND NULLIF(nft_address, '') IS NOT NULL
                    RETURNING *;
                    """,
                    deal_code.upper(), receipt_hash, admin_id,
                )
                if not row:
                    return None
                await conn.execute(
                    "INSERT INTO users(id) VALUES($1) ON CONFLICT(id) DO NOTHING",
                    admin_id,
                )
                await conn.execute(
                    """INSERT INTO admin_audit_log(
                           admin_user_id, action, target_type, target_id, details
                       ) VALUES($1, 'nft_refund_reconcile', 'deal', $2,
                                jsonb_build_object('reason', $3::text))""",
                    admin_id, deal_code.upper(), "verified recipient receipt: " + receipt_hash,
                )
                return dict(row)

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
                SELECT * FROM (
                    SELECT * FROM deal_messages
                    WHERE deal_code = $1
                    ORDER BY created_at DESC, id DESC
                    LIMIT $2
                ) recent_messages
                ORDER BY created_at ASC, id ASC;
                """,
                deal_code.upper(),
                limit,
            )
            return [dict(r) for r in rows]


    async def store_ton_transaction_candidate(
        self, network: str, account: str, transaction: dict, candidate: dict | None
    ) -> bool:
        """Persist raw chain evidence once; never apply financial effects here."""
        assert self.pool is not None
        tx_hash = normalize_ton_hash(transaction["hash"])
        tx_lt = int(transaction["lt"])
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                INSERT INTO ton_transaction_inbox(
                    network, account, transaction_hash, transaction_lt,
                    raw_transaction, decoded_candidate, status
                )
                VALUES($1, $2, $3, $4, $5::jsonb, $6::jsonb, 'pending_review')
                ON CONFLICT(network, account, transaction_hash) DO NOTHING
                """,
                network.lower(), account, tx_hash,
                tx_lt, json.dumps(transaction, default=str),
                json.dumps(candidate, default=str) if candidate is not None else None,
            )
            return result.endswith("1")

    async def attach_ton_trace_evidence(
        self, network: str, account: str, transaction_hash: str,
        trace: dict, finality: dict, is_finalized: bool, reason: str
    ) -> None:
        """Attach provider trace evidence without changing review status or balances."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE ton_transaction_inbox
                SET trace_snapshot=$4::jsonb,
                    trace_finality=$5::jsonb,
                    trace_is_finalized=$6,
                    trace_review_reason=$7
                WHERE network=$1 AND account=$2 AND transaction_hash=$3
                """,
                network.lower(), account, normalize_ton_hash(transaction_hash),
                json.dumps(trace, default=str), json.dumps(finality, default=str),
                bool(is_finalized), reason,
            )

    async def attach_nft_owner_evidence(
        self, network: str, account: str, transaction_hash: str,
        current_owner: str | None, verified: bool, reason: str
    ) -> None:
        """Persist current NFT ownership lookup; never change deal or wallet state."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE ton_transaction_inbox
                SET nft_current_owner=$4,
                    nft_owner_verified=$5,
                    nft_owner_review_reason=$6
                WHERE network=$1 AND account=$2 AND transaction_hash=$3
                """,
                network.lower(), account, normalize_ton_hash(transaction_hash),
                current_owner, bool(verified), reason,
            )

    async def get_nft_candidates_needing_owner_refresh(
        self, network: str, account: str, limit: int = 50
    ) -> list[dict]:
        """Return NFT notification candidates whose escrow ownership is unconfirmed."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT transaction_hash, decoded_candidate
                FROM ton_transaction_inbox
                WHERE network=$1 AND account=$2
                  AND decoded_candidate->>'kind'='nft_ownership_assigned'
                  AND nft_owner_verified=FALSE
                ORDER BY transaction_lt ASC
                LIMIT $3
                """,
                network.lower(), account, min(max(int(limit), 1), 200),
            )
            return [dict(row) for row in rows]

    async def review_ton_candidate_deal_match(
        self, network: str, account: str, transaction_hash: str
    ) -> dict | None:
        """Match chain evidence to a deal for review only; never transition a deal."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT decoded_candidate, trace_is_finalized, nft_owner_verified
                    FROM ton_transaction_inbox
                    WHERE network=$1 AND account=$2 AND transaction_hash=$3
                    FOR UPDATE
                    """,
                    network.lower(), account, normalize_ton_hash(transaction_hash),
                )
                if not row or not row["decoded_candidate"]:
                    return None

                candidate = row["decoded_candidate"]
                if isinstance(candidate, str):
                    candidate = json.loads(candidate)
                if not isinstance(candidate, dict):
                    status, deal_code, reason = "manual_review", None, "invalid_candidate_payload"
                elif row["trace_is_finalized"] is not True:
                    status, deal_code, reason = "pending", None, "trace_not_finalized"
                else:
                    kind = candidate.get("kind")
                    if kind == "native_ton_transfer":
                        code_match = re.search(
                            r"\bSD-[A-Z0-9]{6}\b",
                            str(candidate.get("comment") or ""),
                            re.IGNORECASE,
                        )
                        deal_code = code_match.group(0).upper() if code_match else None
                        if not deal_code:
                            status, reason = "unmatched", "deal_code_missing_from_comment"
                        else:
                            deal = await conn.fetchrow(
                                "SELECT * FROM deals WHERE deal_code=$1",
                                deal_code,
                            )
                            if not deal:
                                status, reason = "unmatched", "deal_not_found"
                            elif deal["status"] != "nft_deposited":
                                status, reason = "unmatched", "deal_not_awaiting_payment"
                            else:
                                try:
                                    sender = Address(str(candidate.get("sender"))).to_str(False)
                                    buyer = Address(str(deal["buyer_wallet"])).to_str(False)
                                    recipient = Address(str(candidate.get("recipient"))).to_str(False)
                                    escrow = Address(account).to_str(False)
                                except Exception:
                                    sender = buyer = recipient = escrow = ""
                                try:
                                    received_nano = Decimal(str(candidate.get("amount_nano")))
                                    expected_nano = Decimal(str(deal["total_buyer_ton"])) * Decimal("1000000000")
                                except Exception:
                                    received_nano = expected_nano = Decimal("-1")
                                if not sender or sender != buyer:
                                    status, reason = "manual_review", "buyer_wallet_mismatch"
                                elif not recipient or recipient != escrow:
                                    status, reason = "manual_review", "escrow_recipient_mismatch"
                                elif received_nano != expected_nano:
                                    status, reason = "manual_review", "exact_amount_mismatch"
                                else:
                                    status, reason = "matched", "buyer_amount_and_deal_code_match"
                    elif kind == "nft_ownership_assigned":
                        deal_code = None
                        if row["nft_owner_verified"] is not True:
                            status, reason = "pending", "escrow_nft_ownership_unverified"
                        else:
                            try:
                                nft_address = Address(str(candidate.get("nft_item_address"))).to_str(False)
                                previous_owner = Address(str(candidate.get("previous_owner"))).to_str(False)
                            except Exception:
                                nft_address = previous_owner = ""
                            deals = await conn.fetch(
                                "SELECT * FROM deals WHERE status='awaiting_nft'"
                            )
                            matches = []
                            for deal in deals:
                                try:
                                    deal_nft = Address(str(deal["nft_address"])).to_str(False)
                                    seller = Address(str(deal["seller_wallet"])).to_str(False)
                                except Exception:
                                    continue
                                if nft_address and previous_owner and deal_nft == nft_address and seller == previous_owner:
                                    matches.append(deal)
                            if len(matches) == 1:
                                deal_code = matches[0]["deal_code"]
                                status, reason = "matched", "nft_seller_and_item_match"
                            elif len(matches) > 1:
                                status, reason = "manual_review", "multiple_deals_match_nft_and_seller"
                            else:
                                status, reason = "unmatched", "no_awaiting_deal_matches_nft_and_seller"
                    else:
                        status, deal_code, reason = "unmatched", None, "unsupported_candidate_kind"

                await conn.execute(
                    """
                    UPDATE ton_transaction_inbox
                    SET matched_deal_code=$4,
                        deal_match_status=$5,
                        deal_match_reason=$6
                    WHERE network=$1 AND account=$2 AND transaction_hash=$3
                    """,
                    network.lower(), account, normalize_ton_hash(transaction_hash),
                    deal_code, status, reason,
                )
                return {
                    "transaction_hash": normalize_ton_hash(transaction_hash),
                    "matched_deal_code": deal_code,
                    "deal_match_status": status,
                    "deal_match_reason": reason,
                }

    async def get_finalized_ton_candidate(self, network: str, account: str, transaction_hash: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT decoded_candidate, trace_is_finalized
                FROM ton_transaction_inbox
                WHERE network=$1 AND account=$2 AND transaction_hash=$3
                """,
                network.lower(), account, normalize_ton_hash(transaction_hash),
            )
            if not row:
                return None
            candidate = row["decoded_candidate"]
            if isinstance(candidate, str):
                candidate = json.loads(candidate)
            return {"candidate": candidate, "trace_is_finalized": row["trace_is_finalized"] is True}


    async def apply_verified_ton_candidate(self, network: str, account: str, transaction_hash: str) -> dict | None:
        """Atomically convert fully matched, finalized chain evidence into one deal transition."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                evidence = await conn.fetchrow(
                    """
                    SELECT * FROM ton_transaction_inbox
                    WHERE network=$1 AND account=$2 AND transaction_hash=$3
                    FOR UPDATE
                    """,
                    network.lower(), account, normalize_ton_hash(transaction_hash),
                )
                if not evidence or evidence["trace_is_finalized"] is not True:
                    return None
                if evidence["deal_match_status"] != "matched" or not evidence["matched_deal_code"]:
                    return None
                candidate = evidence["decoded_candidate"]
                if isinstance(candidate, str):
                    candidate = json.loads(candidate)
                if not isinstance(candidate, dict):
                    return None
                deal = await conn.fetchrow(
                    "SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE",
                    str(evidence["matched_deal_code"]).upper(),
                )
                if not deal:
                    return None
                deal = dict(deal)
                tx_hash = normalize_ton_hash(evidence["transaction_hash"])
                if await conn.fetchval("SELECT 1 FROM transactions_log WHERE tx_hash=$1", tx_hash):
                    return None

                kind = candidate.get("kind")
                if kind == "nft_ownership_assigned":
                    if evidence["nft_owner_verified"] is not True or deal["status"] != "awaiting_nft":
                        return None
                    try:
                        nft_matches = Address(str(candidate["nft_item_address"])).to_str(False) == Address(str(deal["nft_address"])).to_str(False)
                        seller_matches = Address(str(candidate["previous_owner"])).to_str(False) == Address(str(deal["seller_wallet"])).to_str(False)
                        escrow_matches = Address(str(candidate["recipient"])).to_str(False) == Address(str(account)).to_str(False)
                    except Exception:
                        return None
                    if not (nft_matches and seller_matches and escrow_matches):
                        return None
                    expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.STEP_TIMEOUT_MINUTES)
                    updated = await conn.fetchrow(
                        """
                        UPDATE deals SET status='nft_deposited', nft_deposit_tx=$2,
                            step_expires_at=$3, updated_at=NOW()
                        WHERE deal_code=$1 AND status='awaiting_nft'
                        RETURNING *
                        """,
                        deal["deal_code"], tx_hash, expires_at,
                    )
                    if not updated:
                        return None
                    await self.record_tx(conn, tx_hash, deal["deal_code"], "nft_in", None, "Verified finalized TON NFT ownership transfer")
                elif kind == "native_ton_transfer":
                    if deal["status"] != "nft_deposited":
                        return None
                    try:
                        sender_matches = Address(str(candidate["sender"])).to_str(False) == Address(str(deal["buyer_wallet"])).to_str(False)
                        recipient_matches = Address(str(candidate["recipient"])).to_str(False) == Address(str(account)).to_str(False)
                        received_nano = Decimal(str(candidate["amount_nano"]))
                        expected_nano = Decimal(str(deal["total_buyer_ton"])) * Decimal("1000000000")
                    except Exception:
                        return None
                    if not (sender_matches and recipient_matches) or received_nano != expected_nano:
                        return None
                    amount_ton = received_nano / Decimal("1000000000")
                    await self.record_tx(conn, tx_hash, deal["deal_code"], "ton_in", amount_ton, "Verified finalized exact buyer escrow payment")
                    updated = await conn.fetchrow(
                        """
                        UPDATE deals SET status='paid', payment_tx=$2, payout_state='pending',
                            payment_source='chain', updated_at=NOW()
                        WHERE deal_code=$1 AND status='nft_deposited'
                        RETURNING *
                        """,
                        deal["deal_code"], tx_hash,
                    )
                    if not updated:
                        return None
                else:
                    return None

                await conn.execute(
                    "UPDATE ton_transaction_inbox SET status='verified', reviewed_at=NOW(), review_note=$4 WHERE network=$1 AND account=$2 AND transaction_hash=$3",
                    network.lower(), account, tx_hash, "Applied to deal after finalized trace and exact evidence match",
                )
                return {"kind": kind, "deal": dict(updated), "transaction_hash": tx_hash}


    async def request_nft_refund(self, deal_code: str, seller_id: int) -> dict | None:
        """Queue a refund for the worker; HTTP handlers never broadcast blockchain transactions."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE deals SET status='refund_requested', payout_error=NULL, updated_at=NOW()
                WHERE deal_code=$1 AND seller_id=$2
                  AND status IN ('nft_deposited','awaiting_nft_return')
                RETURNING *
                """,
                deal_code.upper(), seller_id,
            )
            return dict(row) if row else None


    async def list_pending_nft_refunds(self, limit: int = 20) -> list[dict]:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM deals WHERE status='refund_requested' ORDER BY updated_at ASC LIMIT $1",
                min(max(int(limit), 1), 100),
            )
            return [dict(row) for row in rows]


    async def claim_nft_refund_job(self, deal_code: str) -> dict | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE deals SET status='refund_processing', updated_at=NOW()
                WHERE deal_code=$1 AND status='refund_requested'
                RETURNING *
                """,
                deal_code.upper(),
            )
            return dict(row) if row else None

    async def record_nft_refund_submission(self, deal_code: str, tx_hash: str) -> None:
        """Persist the refund broadcast hash before checking recipient ownership."""
        if not tx_hash or len(tx_hash.strip()) < 16:
            raise ValueError("Invalid TON NFT refund transaction hash")
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE deals SET refund_tx=$2,updated_at=NOW()
                   WHERE deal_code=$1 AND status='refund_processing' AND refund_tx IS NULL""",
                deal_code.upper(), tx_hash.strip(),
            )
            if not result.endswith(" 1"):
                raise ValueError("NFT refund is no longer processing or already has a submission hash")



    async def get_ton_candidates_needing_trace_refresh(
        self, network: str, account: str, limit: int = 50
    ) -> list[dict]:
        """Return unresolved candidate rows whose trace may still be finalizing."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT transaction_hash
                FROM ton_transaction_inbox
                WHERE network=$1 AND account=$2
                  AND decoded_candidate IS NOT NULL
                  AND trace_is_finalized=FALSE
                  AND (
                    trace_review_reason IS NULL
                    OR trace_review_reason IN (
                      'trace_has_pending_internal_messages',
                      'trace_structure_incomplete',
                      'trace_lookup_error'
                    )
                  )
                ORDER BY transaction_lt ASC
                LIMIT $3
                """,
                network.lower(), account, min(max(int(limit), 1), 200),
            )
            return [dict(row) for row in rows]

    async def get_ton_transaction_cursor(self, network: str, account: str) -> int | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT last_lt FROM ton_transaction_checkpoints WHERE network=$1 AND account=$2",
                network.lower(), account,
            )
            return int(value) if value is not None else None

    async def mark_ton_transaction_ingested(
        self, network: str, account: str, transaction_lt: int, transaction_hash: str
    ) -> None:
        """Advance the low-level inbox cursor only after its raw row is durable."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                exists = await conn.fetchval(
                    """
                    SELECT 1 FROM ton_transaction_inbox
                    WHERE network=$1 AND account=$2 AND transaction_hash=$3
                    """,
                    network.lower(), account, normalize_ton_hash(transaction_hash),
                )
                if not exists:
                    raise RuntimeError("Cannot advance TON transaction cursor before persisting evidence")
                await conn.execute(
                    """
                    INSERT INTO ton_transaction_checkpoints(network, account, last_lt, last_transaction_hash)
                    VALUES($1, $2, $3, $4)
                    ON CONFLICT(network, account) DO UPDATE
                    SET last_lt=GREATEST(ton_transaction_checkpoints.last_lt, EXCLUDED.last_lt),
                        last_transaction_hash=CASE
                            WHEN EXCLUDED.last_lt >= ton_transaction_checkpoints.last_lt
                            THEN EXCLUDED.last_transaction_hash
                            ELSE ton_transaction_checkpoints.last_transaction_hash
                        END,
                        updated_at=NOW()
                    """,
                    network.lower(), account, int(transaction_lt), normalize_ton_hash(transaction_hash),
                )

    async def get_ton_event_cursor(self, network: str, account: str) -> int | None:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT last_lt FROM ton_event_checkpoints WHERE network=$1 AND account=$2",
                network.lower(), account,
            )
            return int(value) if value is not None else None

    async def is_ton_event_processed(self, event_id: str) -> bool:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            return bool(await conn.fetchval(
                "SELECT 1 FROM ton_processed_events WHERE event_id=$1", event_id
            ))

    async def mark_ton_event_processed(
        self, network: str, account: str, event_id: str, event_lt: int
    ) -> None:
        """Atomically persist event idempotency and advance the account checkpoint."""
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO ton_processed_events(event_id, network, account, event_lt)
                    VALUES($1, $2, $3, $4)
                    ON CONFLICT(event_id) DO NOTHING
                    """,
                    event_id, network.lower(), account, int(event_lt),
                )
                await conn.execute(
                    """
                    INSERT INTO ton_event_checkpoints(network, account, last_lt, last_event_id)
                    VALUES($1, $2, $3, $4)
                    ON CONFLICT(network, account) DO UPDATE
                    SET last_lt=GREATEST(ton_event_checkpoints.last_lt, EXCLUDED.last_lt),
                        last_event_id=CASE
                            WHEN EXCLUDED.last_lt >= ton_event_checkpoints.last_lt
                            THEN EXCLUDED.last_event_id
                            ELSE ton_event_checkpoints.last_event_id
                        END,
                        updated_at=NOW()
                    """,
                    network.lower(), account, int(event_lt), event_id,
                )

db = Database()
