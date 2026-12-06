import secrets
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from app.config import settings
from app.ton_service import normalize_ton_address

NINE = Decimal("0.000000001")


def deposit_amount_matches(received: Decimal, expected: Decimal | None) -> bool:
    if expected is None:
        return False
    return Decimal(received).quantize(NINE, rounding=ROUND_DOWN) == Decimal(expected).quantize(NINE, rounding=ROUND_DOWN)


def calculate_deposit_credit(gross: Decimal, fee_percent: Decimal) -> tuple[Decimal, Decimal]:
    gross = Decimal(gross).quantize(NINE, rounding=ROUND_DOWN)
    if gross <= 0:
        raise ValueError("Сумма пополнения должна быть положительной")
    fee = (gross * Decimal(fee_percent) / Decimal("100")).quantize(NINE, rounding=ROUND_DOWN)
    return fee, gross - fee


class WalletService:
    def __init__(self):
        self.pool = None

    def bind(self, pool):
        self.pool = pool

    def _pool(self):
        if self.pool is None:
            raise RuntimeError("Wallet database is not initialized")
        return self.pool

    async def create_deposit_intent(self, user_id: int, expected_amount: Decimal) -> dict:
        pool = self._pool()
        expected_amount = Decimal(expected_amount).quantize(NINE, rounding=ROUND_DOWN)
        if expected_amount < settings.WALLET_MIN_DEPOSIT_TON:
            raise ValueError(f"Минимальное пополнение: {settings.WALLET_MIN_DEPOSIT_TON} TON")
        if expected_amount <= 0:
            raise ValueError("Сумма пополнения должна быть положительной")
        memo = "SDW-" + secrets.token_hex(8).upper()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO wallet_accounts(user_id) VALUES($1) ON CONFLICT DO NOTHING",
                    user_id,
                )
                row = await conn.fetchrow(
                    """INSERT INTO wallet_deposit_intents(user_id,memo,expected_ton,expires_at)
                       VALUES($1,$2,$3,NOW()+INTERVAL '2 hours')
                       RETURNING id,memo,expected_ton,expires_at""",
                    user_id, memo, expected_amount,
                )
        return {
            "intent_id": row["id"], "memo": row["memo"],
            "expected_ton": str(row["expected_ton"]),
            "expires_at": row["expires_at"].isoformat(),
            "address": settings.WALLET_DEPOSIT_ADDRESS,
            "network": settings.TON_NETWORK,
            "minimum_ton": str(settings.WALLET_MIN_DEPOSIT_TON),
            "fee_percent": str(settings.WALLET_DEPOSIT_FEE_PERCENT),
        }

    async def credit_deposit(self, tx_id: str, memo: str, sender: str, gross: Decimal, allow_credit: bool = True) -> dict | None:
        """Credit only an exact-amount, uniquely matched TON transfer; retain all exceptions for review."""
        pool = self._pool()
        gross = Decimal(gross).quantize(NINE, rounding=ROUND_DOWN)
        if gross <= 0 or not tx_id:
            return None
        normalized_memo = memo.strip().upper()
        async with pool.acquire() as conn:
            async with conn.transaction():
                if await conn.fetchval("SELECT 1 FROM wallet_deposits WHERE chain_tx_id=$1", tx_id):
                    return None
                if await conn.fetchval("SELECT 1 FROM wallet_deposit_reviews WHERE chain_tx_id=$1", tx_id):
                    return None
                intent = await conn.fetchrow(
                    """SELECT * FROM wallet_deposit_intents WHERE memo=$1 FOR UPDATE""",
                    normalized_memo,
                )
                if not intent:
                    await conn.execute(
                        """INSERT INTO wallet_deposit_reviews(memo,chain_tx_id,sender_wallet,received_ton,reason)
                           VALUES($1,$2,$3,$4,'Не найден платёжный комментарий') ON CONFLICT(chain_tx_id) DO NOTHING""",
                        normalized_memo, tx_id, sender, gross,
                    )
                    await conn.execute(
                        """INSERT INTO transactions_log(tx_hash,deal_code,direction,amount_ton,details)
                           VALUES($1,NULL,'wallet_deposit_review',$2,'unmatched memo') ON CONFLICT(tx_hash) DO NOTHING""",
                        tx_id, gross,
                    )
                    return {"status": "manual_review", "reason": "unknown_memo"}
                if intent["status"] != "pending" or intent["expires_at"] <= datetime.now(timezone.utc):
                    await conn.execute(
                        """INSERT INTO wallet_deposit_reviews(intent_id,memo,chain_tx_id,sender_wallet,received_ton,expected_ton,reason)
                           VALUES($1,$2,$3,$4,$5,$6,'Реквизиты истекли или уже использованы')
                           ON CONFLICT(chain_tx_id) DO NOTHING""",
                        intent["id"], normalized_memo, tx_id, sender, gross, intent["expected_ton"],
                    )
                    await conn.execute(
                        """INSERT INTO transactions_log(tx_hash,deal_code,direction,amount_ton,details)
                           VALUES($1,NULL,'wallet_deposit_review',$2,'expired or used intent') ON CONFLICT(tx_hash) DO NOTHING""",
                        tx_id, gross,
                    )
                    return {"status": "manual_review", "reason": "expired_or_used"}
                expected = intent["expected_ton"]
                if not deposit_amount_matches(gross, Decimal(str(expected)) if expected is not None else None):
                    await conn.execute(
                        "UPDATE wallet_deposit_intents SET status='under_review' WHERE id=$1",
                        intent["id"],
                    )
                    reason = "Сумма перевода не совпадает с заявленной" if expected is not None else "У старой заявки не зафиксирована ожидаемая сумма"
                    await conn.execute(
                        """INSERT INTO wallet_deposit_reviews(intent_id,memo,chain_tx_id,sender_wallet,received_ton,expected_ton,reason)
                           VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(chain_tx_id) DO NOTHING""",
                        intent["id"], normalized_memo, tx_id, sender, gross, expected, reason,
                    )
                    await conn.execute(
                        """INSERT INTO transactions_log(tx_hash,deal_code,direction,amount_ton,details)
                           VALUES($1,NULL,'wallet_deposit_review',$2,$3) ON CONFLICT(tx_hash) DO NOTHING""",
                        tx_id, gross, reason,
                    )
                    return {"status": "manual_review", "reason": "amount_mismatch"}
                if not allow_credit:
                    await conn.execute("UPDATE wallet_deposit_intents SET status='under_review' WHERE id=$1", intent["id"])
                    await conn.execute(
                        """INSERT INTO wallet_deposit_reviews(intent_id,memo,chain_tx_id,sender_wallet,received_ton,expected_ton,reason)
                           VALUES($1,$2,$3,$4,$5,$6,'Приём средств отключён для этой сети/окружения')
                           ON CONFLICT(chain_tx_id) DO NOTHING""",
                        intent["id"], normalized_memo, tx_id, sender, gross, expected,
                    )
                    await conn.execute(
                        """INSERT INTO transactions_log(tx_hash,deal_code,direction,amount_ton,details)
                           VALUES($1,NULL,'wallet_deposit_review',$2,'custody disabled') ON CONFLICT(tx_hash) DO NOTHING""",
                        tx_id, gross,
                    )
                    return {"status": "manual_review", "reason": "custody_disabled"}
                user_id = intent["user_id"]
                fee, credited = calculate_deposit_credit(gross, settings.WALLET_DEPOSIT_FEE_PERCENT)
                await conn.execute(
                    "INSERT INTO wallet_deposits(user_id,intent_id,chain_tx_id,sender_wallet,gross_ton,fee_ton,credited_ton) VALUES($1,$2,$3,$4,$5,$6,$7)",
                    user_id, intent["id"], tx_id, sender, gross, fee, credited,
                )
                await conn.execute(
                    "UPDATE wallet_accounts SET available_ton=available_ton+$2,updated_at=NOW() WHERE user_id=$1",
                    user_id, credited,
                )
                await conn.execute("UPDATE wallet_platform_account SET balance_ton=balance_ton+$1 WHERE id=1", fee)
                await conn.execute(
                    """INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
                       VALUES('deposit_fee',$1,$2,$3)""",
                    fee, tx_id, "platform-deposit-fee:" + tx_id,
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,idempotency_key,reference_type,reference_id,details)
                       VALUES($1,'deposit',$2,$3,'deposit',$4,jsonb_build_object('gross_ton',$5::text,'fee_ton',$6::text,'sender',$7::text))""",
                    user_id, credited, "deposit:" + tx_id, tx_id, str(gross), str(fee), sender or "",
                )
                await conn.execute("UPDATE wallet_deposit_intents SET status='credited' WHERE id=$1", intent["id"])
                await conn.execute(
                    """INSERT INTO transactions_log(tx_hash,deal_code,direction,amount_ton,details)
                       VALUES($1,NULL,'wallet_deposit',$2,'credited to internal wallet') ON CONFLICT(tx_hash) DO NOTHING""",
                    tx_id, gross,
                )
                return {"status": "credited", "user_id": user_id, "gross_ton": str(gross), "fee_ton": str(fee), "credited_ton": str(credited)}

    async def admin_deposit_reviews(self, limit: int = 100) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT r.id,r.memo,r.chain_tx_id,r.sender_wallet,r.received_ton,r.expected_ton,r.reason,
                          r.status,r.created_at,i.user_id
                   FROM wallet_deposit_reviews r LEFT JOIN wallet_deposit_intents i ON i.id=r.intent_id
                   WHERE r.status='pending_review' ORDER BY r.created_at LIMIT $1""",
                limit,
            )
            return [{
                "id":r["id"],"memo":r["memo"],"chain_tx_id":r["chain_tx_id"],
                "sender_wallet":r["sender_wallet"],"received_ton":str(r["received_ton"]),
                "expected_ton":str(r["expected_ton"]) if r["expected_ton"] is not None else None,
                "reason":r["reason"],"user_id":r["user_id"],"created_at":r["created_at"].isoformat(),
            } for r in rows]

    async def credit_deposit_review(self, review_id: int, admin_id: int) -> None:
        """Admin may credit only a review linked to a known user intent; unknown memos require off-chain refund."""
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                review = await conn.fetchrow("SELECT * FROM wallet_deposit_reviews WHERE id=$1 FOR UPDATE", review_id)
                if not review or review["status"] != "pending_review" or not review["intent_id"]:
                    raise ValueError("Заявка не найдена или требует ручного возврата/идентификации")
                intent = await conn.fetchrow("SELECT * FROM wallet_deposit_intents WHERE id=$1 FOR UPDATE", review["intent_id"])
                if not intent or intent["status"] not in ("under_review", "pending"):
                    raise ValueError("Платёжная заявка уже обработана")
                if await conn.fetchval("SELECT 1 FROM wallet_deposits WHERE chain_tx_id=$1", review["chain_tx_id"]):
                    raise ValueError("Этот перевод уже зачислен")
                gross = Decimal(str(review["received_ton"]))
                fee, credited = calculate_deposit_credit(gross, settings.WALLET_DEPOSIT_FEE_PERCENT)
                user_id = intent["user_id"]
                await conn.execute(
                    """INSERT INTO wallet_deposits(user_id,intent_id,chain_tx_id,sender_wallet,gross_ton,fee_ton,credited_ton)
                       VALUES($1,$2,$3,$4,$5,$6,$7)""",
                    user_id,intent["id"],review["chain_tx_id"],review["sender_wallet"],gross,fee,credited,
                )
                await conn.execute("UPDATE wallet_accounts SET available_ton=available_ton+$2,updated_at=NOW() WHERE user_id=$1",user_id,credited)
                await conn.execute("UPDATE wallet_platform_account SET balance_ton=balance_ton+$1 WHERE id=1",fee)
                await conn.execute(
                    """INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
                       VALUES('deposit_fee',$1,$2,$3)""",
                    fee,review["chain_tx_id"],"platform-deposit-fee:"+review["chain_tx_id"],
                )
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,idempotency_key,reference_type,reference_id,details)
                       VALUES($1,'deposit',$2,$3,'deposit',$4,jsonb_build_object('gross_ton',$5::text,'fee_ton',$6::text,'sender',$7::text,'admin_review',$8::text))""",
                    user_id,credited,"deposit:"+review["chain_tx_id"],review["chain_tx_id"],str(gross),str(fee),review["sender_wallet"] or "",str(admin_id),
                )
                await conn.execute("UPDATE wallet_deposit_intents SET status='credited' WHERE id=$1",intent["id"])
                await conn.execute(
                    "UPDATE wallet_deposit_reviews SET status='credited',reviewed_by=$2,resolved_at=NOW() WHERE id=$1",
                    review_id,admin_id,
                )
                await conn.execute(
                    """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                       VALUES($1,'credit_deposit_review','deposit_review',$2,jsonb_build_object('chain_tx_id',$3::text,'user_id',$4::text,'credited_ton',$5::text))""",
                    admin_id, str(review_id), review["chain_tx_id"], str(user_id), str(credited),
                )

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
                "vip_tier": tier,
                "vip_discount_percent": str({
                    "silver": settings.VIP_SILVER_DISCOUNT_PERCENT,
                    "gold": settings.VIP_GOLD_DISCOUNT_PERCENT,
                    "platinum": settings.VIP_PLATINUM_DISCOUNT_PERCENT,
                }.get(tier, Decimal("0"))),
                "deals_completed": deals,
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
        amount = Decimal(amount).quantize(NINE, rounding=ROUND_DOWN)
        if amount <= 0 or amount < settings.WALLET_MIN_WITHDRAW_TON:
            raise ValueError(f"Минимальный вывод: {settings.WALLET_MIN_WITHDRAW_TON} TON")
        destination = normalize_ton_address(destination)
        pool = self._pool()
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
                deal_row = await conn.fetchrow("SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE", deal_code.upper())
                if not deal_row:
                    raise ValueError("Сделка не найдена")
                deal = dict(deal_row)
                if user_id not in (deal["seller_id"], deal["buyer_id"], deal["creator_id"]):
                    raise PermissionError("Только участник сделки может открыть спор")
                allowed = deal["status"] in ("nft_deposited", "awaiting_nft_return")
                allowed = allowed or (
                    deal["status"] == "paid"
                    and deal.get("payment_source") in ("wallet", "chain")
                    and deal.get("payout_state") == "pending"
                )
                if not allowed:
                    raise ValueError("Спор можно открыть до оплаты или пока внутренние средства ещё не отправлены в выплату")
                existing = await conn.fetchval("SELECT 1 FROM deal_disputes WHERE deal_code=$1", deal_code.upper())
                if existing:
                    raise ValueError("По этой сделке уже открывался спор")
                dispute = await conn.fetchrow(
                    """INSERT INTO deal_disputes(deal_code,opened_by,reason,previous_deal_status)
                       VALUES($1,$2,$3,$4) RETURNING id,status,created_at""",
                    deal_code.upper(), user_id, reason.strip(), deal["status"],
                )
                await conn.execute("UPDATE deals SET status='disputed',updated_at=NOW() WHERE deal_code=$1", deal_code.upper())
                return {"id": dispute["id"], "status": dispute["status"], "created_at": dispute["created_at"].isoformat()}

    async def finance_reconciliation(self, limit: int = 100) -> dict:
        """Read-only comparison of wallet balances against immutable ledger totals."""
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT a.user_id,a.available_ton,a.locked_ton,
                          COALESCE(SUM(l.available_delta),0) AS ledger_available,
                          COALESCE(SUM(l.locked_delta),0) AS ledger_locked
                   FROM wallet_accounts a
                   LEFT JOIN wallet_ledger l ON l.user_id=a.user_id
                   GROUP BY a.user_id,a.available_ton,a.locked_ton
                   HAVING a.available_ton <> COALESCE(SUM(l.available_delta),0)
                       OR a.locked_ton <> COALESCE(SUM(l.locked_delta),0)
                   ORDER BY a.user_id LIMIT $1""", limit,
            )
            platform = await conn.fetchrow(
                """SELECT p.balance_ton,
                          COALESCE((SELECT SUM(amount_ton) FROM wallet_platform_ledger),0) AS ledger_balance
                   FROM wallet_platform_account p WHERE p.id=1"""
            )
            totals = await conn.fetchrow(
                """SELECT COALESCE(SUM(available_ton),0) AS available,
                          COALESCE(SUM(locked_ton),0) AS locked FROM wallet_accounts"""
            )
            pending = await conn.fetchrow(
                """SELECT
                    (SELECT COUNT(*) FROM wallet_withdrawals WHERE status IN ('processing','manual_review')) AS withdrawals,
                    (SELECT COUNT(*) FROM deals
                     WHERE status='paid'
                       AND payout_state IN ('sending','nft_sent','seller_paid','fee_paid','nft_sending','manual_review')) AS deal_payouts,
                    (SELECT COUNT(*) FROM deals
                     WHERE status IN ('refund_requested','refund_processing','refund_review')) AS nft_refunds"""
            )
            mismatches = [{
                "user_id": r["user_id"], "available_ton": str(r["available_ton"]),
                "ledger_available_ton": str(r["ledger_available"]),
                "locked_ton": str(r["locked_ton"]),
                "ledger_locked_ton": str(r["ledger_locked"]),
            } for r in rows]
            platform_mismatch = bool(platform and platform["balance_ton"] != platform["ledger_balance"])
            return {
                "status": "attention_required" if mismatches or platform_mismatch else "balanced",
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "user_mismatches": mismatches,
                "platform": None if not platform else {
                    "balance_ton": str(platform["balance_ton"]),
                    "ledger_balance_ton": str(platform["ledger_balance"]),
                    "mismatch": platform_mismatch,
                },
                "totals": {"available_ton": str(totals["available"]), "locked_ton": str(totals["locked"])},
                "stuck_operations": {k: int(pending[k]) for k in pending.keys()},
            }

    async def admin_audit_log(self, limit: int = 100) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT a.id,a.admin_user_id,u.username,a.action,a.target_type,a.target_id,a.details,a.created_at
                   FROM admin_audit_log a JOIN users u ON u.id=a.admin_user_id
                   ORDER BY a.created_at DESC,a.id DESC LIMIT $1""", limit,
            )
            return [{
                "id": r["id"], "admin_user_id": r["admin_user_id"], "username": r["username"],
                "action": r["action"], "target_type": r["target_type"], "target_id": r["target_id"],
                "details": r["details"], "created_at": r["created_at"].isoformat(),
            } for r in rows]

    async def admin_overview(self) -> dict:
        pool = self._pool()
        async with pool.acquire() as conn:
            users = await conn.fetchval("SELECT COUNT(*) FROM users")
            open_disputes = await conn.fetchval("SELECT COUNT(*) FROM deal_disputes WHERE status='open'")
            pending_withdrawals = await conn.fetchval("SELECT COUNT(*) FROM wallet_withdrawals WHERE status IN ('pending_review','approved','processing','manual_review')")
            pending_deposit_reviews = await conn.fetchval("SELECT COUNT(*) FROM wallet_deposit_reviews WHERE status='pending_review'")
            pending_wallet_payouts = await conn.fetchval("SELECT COUNT(*) FROM deals WHERE payment_source='wallet' AND status='paid' AND payout_state IN ('nft_sending','manual_review','nft_sent')")
            deposits = await conn.fetchval("SELECT COALESCE(SUM(gross_ton),0) FROM wallet_deposits")
            accounts = await conn.fetchrow("SELECT COALESCE(SUM(available_ton),0) AS available,COALESCE(SUM(locked_ton),0) AS locked FROM wallet_accounts")
            platform = await conn.fetchval("SELECT balance_ton FROM wallet_platform_account WHERE id=1")
            return {"users": int(users), "open_disputes": int(open_disputes), "pending_withdrawals": int(pending_withdrawals), "pending_deposit_reviews": int(pending_deposit_reviews), "pending_wallet_payouts": int(pending_wallet_payouts),
                    "gross_deposits_ton": str(deposits), "user_available_ton": str(accounts["available"]), "user_locked_ton": str(accounts["locked"]), "platform_reserve_ton": str(platform or 0)}

    async def admin_withdrawals(self, limit: int = 100) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT w.*,u.username,COALESCE(a.approval_count,0) AS approval_count,
                          COALESCE(a.approving_admin_ids,ARRAY[]::BIGINT[]) AS approving_admin_ids
                   FROM wallet_withdrawals w JOIN users u ON u.id=w.user_id
                   LEFT JOIN LATERAL (
                       SELECT COUNT(*)::int AS approval_count,ARRAY_AGG(admin_user_id ORDER BY created_at,id) AS approving_admin_ids
                       FROM wallet_withdrawal_approvals WHERE withdrawal_id=w.id
                   ) a ON TRUE
                   WHERE w.status IN ('pending_review','approved','processing','manual_review')
                   ORDER BY w.created_at LIMIT $1""", limit
            )
            return [{"id":r["id"],"user_id":r["user_id"],"username":r["username"],"amount_ton":str(r["amount_ton"]),
                     "destination_wallet":r["destination_wallet"],"status":r["status"],
                     "payout_tx":r["payout_tx"],"payout_receipt_tx":r["payout_receipt_tx"],
                     "approval_count":r["approval_count"],"approving_admin_ids":r["approving_admin_ids"],
                     "created_at":r["created_at"].isoformat()} for r in rows]

    async def get_withdrawal_for_reconciliation(self, withdrawal_id: int) -> dict | None:
        """Read the immutable payment intent needed for recipient-side chain verification."""
        pool = self._pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT id, user_id, amount_ton, destination_wallet, status
                   FROM wallet_withdrawals WHERE id=$1""",
                withdrawal_id,
            )
            return dict(row) if row else None

    async def approve_withdrawal(self, withdrawal_id: int, admin_id: int, note: str = "") -> dict:
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """SELECT id,amount_ton,destination_wallet,status FROM wallet_withdrawals
                       WHERE id=$1 FOR UPDATE""", withdrawal_id,
                )
                if not row or row["status"] != "pending_review":
                    raise ValueError("Заявка не найдена или уже обработана")
                amount = Decimal(str(row["amount_ton"]))
                threshold = settings.HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON
                if amount >= threshold:
                    await conn.execute(
                        """INSERT INTO wallet_withdrawal_approvals(withdrawal_id,admin_user_id,note)
                           VALUES($1,$2,$3) ON CONFLICT(withdrawal_id,admin_user_id) DO NOTHING""",
                        withdrawal_id, admin_id, note[:500],
                    )
                    approvals = await conn.fetch(
                        """SELECT admin_user_id FROM wallet_withdrawal_approvals
                           WHERE withdrawal_id=$1 ORDER BY created_at,id""", withdrawal_id,
                    )
                    admin_ids = [int(item["admin_user_id"]) for item in approvals]
                    if len(set(admin_ids)) < 2:
                        await conn.execute(
                            """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                               VALUES($1,'withdrawal_first_approval','withdrawal',$2,
                                      jsonb_build_object('amount_ton',$3::text,'threshold_ton',$4::text,'note',$5::text))""",
                            admin_id, str(withdrawal_id), str(amount), str(threshold), note[:500],
                        )
                        return {"status": "awaiting_second_approval", "approvals": len(set(admin_ids)),
                                "required_approvals": 2, "threshold_ton": str(threshold)}
                    await conn.execute(
                        """UPDATE wallet_withdrawals SET status='approved',reviewed_by=$2,
                           review_note=$3,updated_at=NOW() WHERE id=$1 AND status='pending_review'""",
                        withdrawal_id, admin_id, note[:500],
                    )
                    await conn.execute(
                        """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                           VALUES($1,'withdrawal_second_approval','withdrawal',$2,
                                  jsonb_build_object('amount_ton',$3::text,'approving_admins',$4::jsonb))""",
                        admin_id, str(withdrawal_id), str(amount), __import__("json").dumps(admin_ids),
                    )
                    return {"status": "approved", "approvals": 2, "required_approvals": 2}
                await conn.execute(
                    """UPDATE wallet_withdrawals SET status='approved',reviewed_by=$2,review_note=$3,updated_at=NOW()
                       WHERE id=$1 AND status='pending_review'""",
                    withdrawal_id, admin_id, note[:500],
                )
                await conn.execute(
                    """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                       VALUES($1,'approve_withdrawal','withdrawal',$2,
                              jsonb_build_object('amount_ton',$3::text,'destination_wallet',$4::text,'note',$5::text))""",
                    admin_id, str(withdrawal_id), str(amount), row["destination_wallet"], note[:500],
                )
                return {"status": "approved", "approvals": 1, "required_approvals": 1}

    async def list_approved_withdrawals(self, limit: int = 20) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id,user_id,amount_ton,destination_wallet FROM wallet_withdrawals
                   WHERE status='approved' ORDER BY created_at LIMIT $1""", limit,
            )
            return [dict(r) for r in rows]

    async def claim_withdrawal(self, withdrawal_id: int) -> dict | None:
        pool = self._pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE wallet_withdrawals SET status='processing',updated_at=NOW()
                   WHERE id=$1 AND status='approved' RETURNING *""", withdrawal_id,
            )
            return dict(row) if row else None

    async def record_withdrawal_submission(self, withdrawal_id: int, tx_hash: str) -> None:
        if not tx_hash or len(tx_hash.strip()) < 16:
            raise ValueError("Invalid TON withdrawal transaction hash")
        pool = self._pool()
        async with pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE wallet_withdrawals SET payout_tx=$2,updated_at=NOW()
                   WHERE id=$1 AND status='processing' AND payout_tx IS NULL""",
                withdrawal_id, tx_hash.strip(),
            )
            if not result.endswith("1"):
                raise ValueError("Withdrawal is no longer processing or already has a submitted transaction")

    async def mark_withdrawal_manual_review(self, withdrawal_id: int, error: str) -> None:
        pool = self._pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE wallet_withdrawals SET status='manual_review',review_note=$2,updated_at=NOW()
                   WHERE id=$1 AND status='processing'""", withdrawal_id, error[:500],
            )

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
                await conn.execute(
                    """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                       VALUES($1,'reject_withdrawal','withdrawal',$2,jsonb_build_object('note',$3::text,'user_id',$4::text))""",
                    admin_id, str(withdrawal_id), note[:500], str(row["user_id"]),
                )

    async def mark_withdrawal_paid(self, withdrawal_id: int, admin_id: int | None, tx_hash: str, from_worker: bool = False) -> dict:
        pool = self._pool()
        if not tx_hash or len(tx_hash.strip()) < 16:
            raise ValueError("Укажите подтверждённый hash TON-транзакции")
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM wallet_withdrawals WHERE id=$1 FOR UPDATE", withdrawal_id)
                if not row:
                    raise ValueError("Заявка не найдена")
                if from_worker:
                    allowed = row["status"] == "processing"
                else:
                    automation_enabled = settings.WALLET_CUSTODY_ENABLED and settings.PAYOUT_AUTOMATION_ENABLED
                    allowed = row["status"] == "manual_review" or (row["status"] == "approved" and not automation_enabled)
                    if allowed and admin_id is not None and Decimal(str(row["amount_ton"])) >= settings.HIGH_VALUE_WITHDRAWAL_THRESHOLD_TON:
                        approvals = await conn.fetch(
                            """SELECT admin_user_id,tx_hash FROM wallet_withdrawal_approvals
                               WHERE withdrawal_id=$1 ORDER BY created_at,id""", withdrawal_id,
                        )
                        expected_hashes = {str(item["tx_hash"]).strip() for item in approvals if item["tx_hash"]}
                        if expected_hashes and expected_hashes != {tx_hash.strip()}:
                            raise ValueError("Hash транзакции не совпадает с первым подтверждением")
                        admin_ids = {int(item["admin_user_id"]) for item in approvals}
                        if len(admin_ids) < 2:
                            await conn.execute(
                                """INSERT INTO wallet_withdrawal_approvals(withdrawal_id,admin_user_id,note,tx_hash)
                                   VALUES($1,$2,$3,$4) ON CONFLICT(withdrawal_id,admin_user_id) DO NOTHING""",
                                withdrawal_id, admin_id, "Подтверждение ручной фиксации выплаты", tx_hash.strip(),
                            )
                            approvals = await conn.fetch(
                                """SELECT admin_user_id,tx_hash FROM wallet_withdrawal_approvals
                                   WHERE withdrawal_id=$1 ORDER BY created_at,id""", withdrawal_id,
                            )
                            admin_ids = {int(item["admin_user_id"]) for item in approvals}
                            if len(admin_ids) < 2:
                                await conn.execute(
                                    """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                                       VALUES($1,'withdrawal_manual_payment_first_approval','withdrawal',$2,
                                              jsonb_build_object('amount_ton',$3::text,'tx_hash',$4::text))""",
                                    admin_id, str(withdrawal_id), str(row["amount_ton"]), tx_hash.strip(),
                                )
                                return {"status": "awaiting_second_approval", "approvals": len(admin_ids),
                                        "required_approvals": 2}
                if not allowed:
                    raise ValueError("Заявка не ожидает ручного подтверждения выплаты")
                await conn.execute(
                    "UPDATE wallet_withdrawals SET status='paid',payout_tx=COALESCE(NULLIF(payout_tx, ''),$2),payout_receipt_tx=$2,reviewed_by=COALESCE($3,reviewed_by),updated_at=NOW() WHERE id=$1",
                    withdrawal_id, tx_hash.strip(), admin_id
                )
                await conn.execute("UPDATE wallet_accounts SET locked_ton=locked_ton-$2,updated_at=NOW() WHERE user_id=$1", row["user_id"], row["amount_ton"])
                await conn.execute(
                    """INSERT INTO wallet_ledger(user_id,entry_type,locked_delta,idempotency_key,reference_type,reference_id,details)
                       VALUES($1,'withdrawal_paid',$2,$3,'withdrawal',$4,jsonb_build_object('tx_hash',$5::text,'reviewed_by',$6::text))""",
                    row["user_id"], -row["amount_ton"], f"withdrawal-paid:{withdrawal_id}", str(withdrawal_id), tx_hash.strip(), str(admin_id)
                )
                if admin_id is not None:
                    await conn.execute(
                        """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                           VALUES($1,'mark_withdrawal_paid','withdrawal',$2,jsonb_build_object('tx_hash',$3::text))""",
                        admin_id, str(withdrawal_id), tx_hash.strip(),
                    )
                return {"status": "paid"}


    async def mark_stale_withdrawals_for_review(self) -> int:
        pool = self._pool()
        async with pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE wallet_withdrawals SET status='manual_review',
                   review_note=CASE
                     WHEN payout_tx IS NULL THEN 'Воркер перезапустился во время выплаты; проверьте сеть перед повторным действием'
                     ELSE 'Воркер перезапустился после отправки; проверьте TON-транзакцию: ' || payout_tx
                   END,
                   updated_at=NOW()
                   WHERE status='processing' AND updated_at < NOW()-INTERVAL '10 minutes'"""
            )
            return int(result.split()[-1])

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

    async def add_dispute_message(self, deal_code: str, user_id: int, body: str) -> dict:
        text = body.strip()
        if not text or len(text) > 4000:
            raise ValueError("Сообщение должно содержать от 1 до 4000 символов")
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                dispute = await conn.fetchrow(
                    """SELECT dd.id,dd.status,d.seller_id,d.buyer_id,d.creator_id
                       FROM deal_disputes dd JOIN deals d ON d.deal_code=dd.deal_code
                       WHERE dd.deal_code=$1 FOR UPDATE OF dd,d""",
                    deal_code.upper(),
                )
                if not dispute:
                    raise ValueError("Спор по этой сделке не найден")
                if user_id not in (dispute["seller_id"], dispute["buyer_id"], dispute["creator_id"]):
                    raise PermissionError("Только участник сделки может писать в спор")
                if dispute["status"] != "open":
                    raise ValueError("Обсуждение спора закрыто")
                row = await conn.fetchrow(
                    """INSERT INTO deal_dispute_messages(dispute_id,sender_id,body)
                       VALUES($1,$2,$3)
                       RETURNING id,sender_id,body,created_at""",
                    dispute["id"], user_id, text,
                )
                return {"id": row["id"], "sender_id": row["sender_id"],
                        "body": row["body"], "created_at": row["created_at"].isoformat()}

    async def list_dispute_messages(self, deal_code: str, user_id: int, is_admin: bool = False) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            dispute = await conn.fetchrow(
                """SELECT dd.id,dd.status,d.seller_id,d.buyer_id,d.creator_id
                   FROM deal_disputes dd JOIN deals d ON d.deal_code=dd.deal_code
                   WHERE dd.deal_code=$1""",
                deal_code.upper(),
            )
            if not dispute:
                raise ValueError("Спор по этой сделке не найден")
            if not is_admin and user_id not in (dispute["seller_id"], dispute["buyer_id"], dispute["creator_id"]):
                raise PermissionError("Только участник сделки может читать спор")
            rows = await conn.fetch(
                """SELECT m.id,m.sender_id,u.username,m.body,m.created_at
                   FROM deal_dispute_messages m JOIN users u ON u.id=m.sender_id
                   WHERE m.dispute_id=$1 ORDER BY m.created_at,m.id LIMIT 500""",
                dispute["id"],
            )
            return [{"id": r["id"], "sender_id": r["sender_id"], "username": r["username"],
                     "body": r["body"], "created_at": r["created_at"].isoformat()} for r in rows]

    async def list_admin_dispute_messages(self, dispute_id: int) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT m.id,m.sender_id,u.username,m.body,m.created_at
                   FROM deal_dispute_messages m JOIN users u ON u.id=m.sender_id
                   WHERE m.dispute_id=$1 ORDER BY m.created_at,m.id LIMIT 500""",
                dispute_id,
            )
            return [{"id": r["id"], "sender_id": r["sender_id"], "username": r["username"],
                     "body": r["body"], "created_at": r["created_at"].isoformat()} for r in rows]

    async def admin_disputes(self, limit: int = 100) -> list[dict]:
        pool = self._pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT d.*,u.username FROM deal_disputes d
                   JOIN users u ON u.id=d.opened_by
                   WHERE d.status='open' ORDER BY d.created_at LIMIT $1""", limit
            )
            return [{"id":r["id"],"deal_code":r["deal_code"],"opened_by":r["opened_by"],
                     "username":r["username"],"reason":r["reason"],"status":r["status"],"previous_deal_status":r["previous_deal_status"],
                     "created_at":r["created_at"].isoformat()} for r in rows]

    async def resolve_dispute(self, dispute_id: int, admin_id: int, decision: str, resolution: str) -> None:
        if decision not in ("continue", "return_to_seller"):
            raise ValueError("Выберите допустимое решение по спору")
        pool = self._pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                dispute = await conn.fetchrow("SELECT * FROM deal_disputes WHERE id=$1 FOR UPDATE", dispute_id)
                if not dispute or dispute["status"] != "open":
                    raise ValueError("Спор не найден или уже закрыт")
                deal_row = await conn.fetchrow("SELECT * FROM deals WHERE deal_code=$1 FOR UPDATE", dispute["deal_code"])
                if not deal_row or deal_row["status"] != "disputed":
                    raise ValueError("Сделка изменилась; требуется ручная сверка")
                deal = dict(deal_row)
                previous = dispute["previous_deal_status"] or "nft_deposited"
                next_status = previous
                if decision == "continue" and previous == "awaiting_nft_return":
                    next_status = "nft_deposited"
                if decision == "return_to_seller":
                    if previous == "paid":
                        if deal.get("payout_state") != "pending":
                            raise ValueError("Выплата уже началась; требуется ручная сверка")
                        if deal.get("payment_source") == "wallet":
                            buyer_id = deal["buyer_id"]
                            total = Decimal(str(deal["total_buyer_ton"]))
                            await conn.execute("UPDATE wallet_accounts SET available_ton=available_ton+$2,locked_ton=locked_ton-$2,updated_at=NOW() WHERE user_id=$1", buyer_id, total)
                            await conn.execute(
                                """INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id,details)
                                   VALUES($1,'dispute_payment_refund',$2,$3,$4,'deal',$5,jsonb_build_object('dispute_id',$6::text,'admin_id',$7::text))""",
                                buyer_id,total,-total,"dispute-refund-buyer:"+deal["deal_code"],deal["deal_code"],str(dispute_id),str(admin_id),
                            )
                            await conn.execute("UPDATE deals SET payout_state='refunded' WHERE deal_code=$1",deal["deal_code"])
                        elif deal.get("payment_source") == "chain":
                            await conn.execute(
                                """UPDATE deals SET payout_state='manual_review',
                                   payout_error='Admin selected seller return during dispute; refund requires a separate on-chain transaction'
                                   WHERE deal_code=$1""",
                                deal["deal_code"],
                            )
                            next_status = "refund_review"
                        else:
                            raise ValueError("Неизвестный источник оплаты; требуется ручная сверка")
                    if next_status != "refund_review":
                        next_status = "awaiting_nft_return"
                if decision == "continue" and previous == "awaiting_nft_return":
                    await conn.execute(
                        """UPDATE deals SET status=$2,step_expires_at=NOW()+($3 * INTERVAL '1 minute'),updated_at=NOW()
                           WHERE deal_code=$1 AND status='disputed'""",
                        deal["deal_code"], next_status, settings.STEP_TIMEOUT_MINUTES,
                    )
                else:
                    await conn.execute(
                        "UPDATE deals SET status=$2,updated_at=NOW() WHERE deal_code=$1 AND status='disputed'",
                        deal["deal_code"], next_status,
                    )
                await conn.execute(
                    """UPDATE deal_disputes SET status='resolved',decision=$2,resolution=$3,
                       resolved_by=$4,resolved_at=NOW() WHERE id=$1""",
                    dispute_id, decision, resolution[:2000], admin_id,
                )
                await conn.execute(
                    """INSERT INTO admin_audit_log(admin_user_id,action,target_type,target_id,details)
                       VALUES($1,'resolve_dispute','dispute',$2,jsonb_build_object('decision',$3::text,'resolution',$4::text,'deal_code',$5::text))""",
                    admin_id, str(dispute_id), decision, resolution[:2000], deal["deal_code"],
                )


wallet_service = WalletService()
