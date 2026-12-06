import asyncio
import logging
import re
from decimal import Decimal
from app.config import settings
from app.database import db
from app.ton_service import (
    ton_service, addresses_equal, normalize_ton_address, normalize_ton_hash, NANO,
    extract_escrow_transaction_candidate, validate_finalized_trace,
)
from app.bot import notify_deal_users
from app.wallet_service import wallet_service

logger = logging.getLogger("snapdeal.worker")

DEAL_CODE_RE = re.compile(r"SD-[A-Z0-9]{6}", re.IGNORECASE)


def chain_payout_automation_enabled() -> bool:
    """Require explicit custody and payout opt-in on Testnet and Mainnet alike."""
    return settings.WALLET_CUSTODY_ENABLED and settings.PAYOUT_AUTOMATION_ENABLED


async def apply_finalized_candidate(network: str, account: str, transaction_hash: str) -> None:
    evidence = await db.get_finalized_ton_candidate(network, account, transaction_hash)
    if not evidence or evidence.get("trace_is_finalized") is not True:
        return
    candidate = evidence.get("candidate") or {}
    if candidate.get("kind") == "native_ton_transfer":
        memo = str(candidate.get("comment") or "").strip()
        if re.fullmatch(r"SDW-[A-F0-9]{16}", memo, re.IGNORECASE):
            try:
                amount_ton = Decimal(str(candidate["amount_nano"])) / NANO
                allow_credit = settings.TON_NETWORK.lower() == "testnet" or settings.WALLET_CUSTODY_ENABLED
                credited = await wallet_service.credit_deposit(
                    transaction_hash, memo, str(candidate.get("sender") or ""),
                    amount_ton, allow_credit=allow_credit,
                )
                if credited:
                    logger.info(
                        "Finalized wallet deposit candidate %s processed with status=%s",
                        transaction_hash, credited.get("status"),
                    )
            except Exception:
                logger.exception("Finalized wallet deposit %s requires reconciliation", transaction_hash)
                raise
            return

    result = await db.apply_verified_ton_candidate(network, account, transaction_hash)
    if not result:
        return
    deal = result["deal"]
    if result["kind"] == "nft_ownership_assigned":
        message = (
            f"✅ <b>NFT получен гарантом!</b>\n\n"
            f"Сделка: <code>{deal['deal_code']}</code>\n"
            f"Актив: <b>{deal['nft_name']}</b>\n"
            f"Покупателю доступна оплата {deal['total_buyer_ton']} TON."
        )
    else:
        message = (
            f"💰 <b>Оплата по сделке {deal['deal_code']} подтверждена!</b>\n"
            "Запрос на передачу NFT и выплату продавцу поставлен в очередь."
        )
    await notify_deal_users(deal, message)


async def verify_nft_candidate_owner(
    network: str, account: str, transaction_hash: str,
    nft_address: str, escrow_address: str
) -> None:
    """Check current NFT ownership and apply settlement only after all evidence is verified."""
    try:
        info = await ton_service.get_nft_info(nft_address)
        current_owner = info.get("owner_address")
        verified = addresses_equal(current_owner, escrow_address)
        reason = "escrow_is_current_owner" if verified else "nft_not_owned_by_escrow"
    except Exception:
        logger.exception("NFT owner lookup failed for %s", nft_address)
        current_owner, verified, reason = None, False, "nft_owner_lookup_error"
    await db.attach_nft_owner_evidence(
        network, account, transaction_hash, current_owner, verified, reason
    )
    await db.review_ton_candidate_deal_match(network, account, transaction_hash)
    await apply_finalized_candidate(network, account, transaction_hash)


async def refresh_pending_nft_owner_evidence() -> None:
    """Retry current-owner checks until escrow ownership can be established."""
    escrow_addr = ton_service.escrow_address
    if not escrow_addr:
        return
    network = settings.TON_NETWORK.lower()
    rows = await db.get_nft_candidates_needing_owner_refresh(network, escrow_addr, limit=50)
    for row in rows:
        candidate = row.get("decoded_candidate") or {}
        nft_address = candidate.get("nft_item_address")
        if not nft_address:
            continue
        try:
            await verify_nft_candidate_owner(
                network, escrow_addr, str(row["transaction_hash"]),
                nft_address, escrow_addr,
            )
        except Exception:
            logger.exception("Unable to refresh NFT owner evidence for %s", row["transaction_hash"])


async def ingest_low_level_ton_transactions() -> None:
    """Persist low-level TON transactions for review without financial side effects."""
    escrow_addr = ton_service.escrow_address
    if not escrow_addr:
        return
    network = settings.TON_NETWORK.lower()
    cursor = await db.get_ton_transaction_cursor(network, escrow_addr)
    # Bootstrap from the oldest account transaction, then page forward. Starting
    # with the latest page would silently skip older pending deposits when the
    # escrow already has more than 100 transactions.
    after_lt = cursor if cursor is not None else 0
    transactions = await ton_service.fetch_escrow_transactions(
        limit=100, after_lt=after_lt
    )

    for transaction in transactions:
        tx_lt = int(transaction["lt"])
        tx_hash = normalize_ton_hash(transaction["hash"])
        candidate = extract_escrow_transaction_candidate(transaction, escrow_addr)
        await db.store_ton_transaction_candidate(
            network, escrow_addr, transaction, candidate
        )
        if candidate is not None:
            try:
                trace = await ton_service.fetch_trace(tx_hash)
                finalized, reason = validate_finalized_trace(trace)
            except Exception:
                logger.exception("Initial TON trace lookup failed for %s; will retry from inbox", tx_hash)
                trace = {}
                finalized, reason = False, "trace_lookup_error"
            trace_evidence = {"method": "tonapi_trace_structure", "finalized": finalized}
            await db.attach_ton_trace_evidence(
                network, escrow_addr, tx_hash, trace, trace_evidence, finalized, reason
            )
            if candidate.get("kind") == "nft_ownership_assigned":
                await verify_nft_candidate_owner(
                    network, escrow_addr, tx_hash,
                    candidate["nft_item_address"], escrow_addr,
                )
            else:
                await db.review_ton_candidate_deal_match(network, escrow_addr, tx_hash)
                await apply_finalized_candidate(network, escrow_addr, tx_hash)
        await db.mark_ton_transaction_ingested(
            network, escrow_addr, tx_lt, tx_hash
        )


async def refresh_pending_ton_trace_evidence() -> None:
    """Recheck traces that were still finalizing when first ingested."""
    escrow_addr = ton_service.escrow_address
    if not escrow_addr:
        return
    network = settings.TON_NETWORK.lower()
    rows = await db.get_ton_candidates_needing_trace_refresh(network, escrow_addr, limit=50)
    for row in rows:
        tx_hash = normalize_ton_hash(row["transaction_hash"])
        try:
            trace = await ton_service.fetch_trace(tx_hash)
            finalized, reason = validate_finalized_trace(trace)
            trace_evidence = {"method": "tonapi_trace_structure", "finalized": finalized}
            await db.attach_ton_trace_evidence(
                network, escrow_addr, tx_hash, trace, trace_evidence, finalized, reason
            )
            await db.review_ton_candidate_deal_match(network, escrow_addr, tx_hash)
            await apply_finalized_candidate(network, escrow_addr, tx_hash)
        except Exception:
            logger.exception("Unable to refresh TON trace evidence for %s", tx_hash)


async def process_blockchain_events() -> None:
    if not settings.TON_HIGH_LEVEL_EVENTS_ENABLED:
        return
    escrow_addr = ton_service.escrow_address
    if not escrow_addr:
        return
    network = settings.TON_NETWORK.lower()
    cursor = await db.get_ton_event_cursor(network, escrow_addr)
    events = await ton_service.fetch_escrow_events(limit=100, after_lt=cursor)
    if not events:
        return

    # First bootstrap: inspect the newest available page oldest-first. Later
    # polls use after_lt and ascending logical-time order to drain the backlog.
    if cursor is None:
        events = list(reversed(events))

    for event in events:
        if event.get("in_progress"):
            # Never advance past an unfinished trace; it may gain more actions.
            break
        event_id = str(event.get("event_id") or "")
        event_lt = event.get("lt")
        if not event_id or event_lt is None:
            raise RuntimeError("TONAPI event is missing event_id or logical time")
        event_lt = int(event_lt)
        if event.get("is_scam"):
            logger.error("TONAPI flagged escrow event %s as scam; skipping automatic business processing", event_id)
            await db.mark_ton_event_processed(network, escrow_addr, event_id, event_lt)
            continue
        if await db.is_ton_event_processed(event_id):
            await db.mark_ton_event_processed(network, escrow_addr, event_id, event_lt)
            continue

        actions = event.get("actions") or []
        for idx, action in enumerate(actions):
            if action.get("status") != "ok":
                continue
            action_type = action.get("type")
            unique_tx_id = f"{event_id}:{idx}"
            if await db.is_tx_processed(unique_tx_id):
                continue

            if action_type == "NftItemTransfer":
                nft_transfer = action.get("NftItemTransfer") or {}
                recipient = (nft_transfer.get("recipient") or {}).get("address")
                sender = (nft_transfer.get("sender") or {}).get("address")
                nft_addr = nft_transfer.get("nft")
                if nft_addr and sender and addresses_equal(recipient, escrow_addr):
                    try:
                        norm_nft = normalize_ton_address(nft_addr)
                    except Exception:
                        norm_nft = nft_addr

                    deal = await db.confirm_nft_deposit(norm_nft, sender, unique_tx_id)
                    if deal:
                        logger.info("NFT deposited for deal %s (tx=%s)", deal["deal_code"], unique_tx_id)
                        await notify_deal_users(
                            deal,
                            f"✅ <b>NFT получен гарантом!</b>\n\n"
                            f"Сделка: <code>{deal['deal_code']}</code>\n"
                            f"Актив: <b>{deal['nft_name']}</b>\n"
                            f"Покупателю открыта оплата ({deal['total_buyer_ton']} TON). "
                            f"На оплату есть {settings.STEP_TIMEOUT_MINUTES} минут.",
                        )

            elif action_type == "TonTransfer":
                ton_transfer = action.get("TonTransfer") or {}
                recipient = (ton_transfer.get("recipient") or {}).get("address")
                if not addresses_equal(recipient, escrow_addr):
                    continue

                comment = str(ton_transfer.get("comment") or "").strip()
                deposit_match = re.search(r"\bSDW-[A-F0-9]{16}\b", comment, re.IGNORECASE)
                if deposit_match:
                    amount_nano = Decimal(str(ton_transfer.get("amount") or "0"))
                    amount_ton = amount_nano / NANO
                    sender = (ton_transfer.get("sender") or {}).get("address")
                    custody_allowed = settings.TON_NETWORK.lower() == "testnet" or settings.WALLET_CUSTODY_ENABLED
                    try:
                        credited = await wallet_service.credit_deposit(
                            unique_tx_id, deposit_match.group(0), sender or "", amount_ton,
                            allow_credit=custody_allowed,
                        )
                        if credited and credited.get("status") == "credited":
                            logger.info("Wallet deposit credited: user=%s amount=%s TON", credited["user_id"], credited["credited_ton"])
                        elif credited:
                            logger.warning("Wallet deposit requires review: tx=%s reason=%s", unique_tx_id, credited.get("reason"))
                    except Exception:
                        logger.exception("Wallet deposit processing failed for tx %s", unique_tx_id)
                        raise
                    continue

                match = DEAL_CODE_RE.search(comment)
                amount_nano = Decimal(str(ton_transfer.get("amount") or "0"))
                deposit_amount_ton = amount_nano / NANO
                amount_ton = deposit_amount_ton.quantize(Decimal("0.0001"))
                sender = (ton_transfer.get("sender") or {}).get("address")
                if not match:
                    # Do not silently strand transfers sent to the custody address without a valid intent.
                    try:
                        await wallet_service.credit_deposit(unique_tx_id, comment[:40] or "NO-COMMENT", sender or "", deposit_amount_ton)
                    except Exception:
                        logger.exception("Unmatched escrow transfer requires reconciliation: %s", unique_tx_id)
                        raise
                    continue

                deal_code = match.group(0).upper()
                # A matching deal code is not enough: only the registered buyer may fund it.
                candidate = await db.get_deal(deal_code)
                if not candidate or not addresses_equal(sender, candidate.get("buyer_wallet")):
                    logger.warning("Ignoring payment for %s from unexpected sender %s", deal_code, sender)
                    try:
                        await wallet_service.credit_deposit(unique_tx_id, comment[:40] or "NO-COMMENT", sender or "", deposit_amount_ton)
                    except Exception:
                        logger.exception("Unexpected escrow transfer requires reconciliation: %s", unique_tx_id)
                        raise
                    continue

                deal = await db.mark_deal_paid(deal_code, unique_tx_id, amount_ton)
                if not deal:
                    # Wrong amount or an invalid deal state: retain the incoming transfer for review.
                    try:
                        await wallet_service.credit_deposit(unique_tx_id, comment[:40] or deal_code, sender or "", deposit_amount_ton)
                    except Exception:
                        logger.exception("Unmatched deal transfer requires reconciliation: %s", unique_tx_id)
                        raise
                if deal:
                    logger.info("Payment received for deal %s (%s TON)", deal_code, amount_ton)
                    await notify_deal_users(
                        deal,
                        f"💰 <b>Оплата получена!</b>\n\n"
                        f"Сделка: <code>{deal_code}</code>\n"
                        f"Запускаем автоматическую отправку NFT покупателю и TON продавцу...",
                    )
                    if not chain_payout_automation_enabled():
                        logger.warning("Chain payout automation disabled for deal %s; funds remain on escrow for manual reconciliation", deal_code)
                        await notify_deal_users(
                            deal,
                            f"🛡️ Оплата по сделке {deal_code} подтверждена. Выплата временно удерживается для ручной проверки гарантом."
                        )
                        continue
                    claimed = await db.claim_chain_payout(deal_code)
                    if not claimed:
                        continue
                    async def persist_payout_step(step: str, tx_hash: str) -> None:
                        await db.record_chain_payout_step(deal_code, step, tx_hash)
                    try:
                        nft_tx, ton_tx, fee_tx = await ton_service.execute_atomic_payout(
                            claimed, on_step=persist_payout_step
                        )
                        completed = await db.complete_deal_payouts(deal_code, nft_tx, ton_tx, fee_tx)
                        if completed:
                            await notify_deal_users(
                                completed,
                                f"🎉 <b>Сделка {deal_code} успешно завершена!</b>\n\n"
                                f"• NFT отправлен на кошелёк покупателя\n"
                                f"• Выплата {completed['price_ton']} TON отправлена продавцу",
                            )
                        else:
                            await db.mark_chain_payout_manual_review(deal_code, "Blockchain payout completed but DB finalization failed")
                    except Exception as payout_exc:
                        logger.exception("Payout failed for deal %s: %s", deal_code, payout_exc)
                        await db.mark_chain_payout_manual_review(deal_code, str(payout_exc))
                        await notify_deal_users(
                            deal,
                            f"⚠️ Выплата по сделке {deal_code} не завершена автоматически и требует ручной сверки. Не отправляйте повторный платёж."
                        )

        # Cursor moves only after every action in this event has been handled.
        # This is deliberately separate from business transaction rows so even
        # irrelevant events cannot pin the scanner or be reprocessed forever.
        await db.mark_ton_event_processed(network, escrow_addr, event_id, event_lt)



async def process_chain_payout_jobs() -> None:
    """Process only pending chain payouts; ambiguous sends remain manual-review-only."""
    await db.mark_stale_chain_payouts_for_review(stale_minutes=5)
    if not chain_payout_automation_enabled():
        return
    jobs = await db.list_chain_payouts_for_review(limit=30)
    for job in jobs:
        deal_code = job["deal_code"]
        if job.get("payout_state") != "pending":
            continue
        claimed = await db.claim_chain_payout(deal_code)
        if not claimed:
            continue
        async def persist_payout_step(step: str, tx_hash: str) -> None:
            await db.record_chain_payout_step(deal_code, step, tx_hash)
        async def persist_payout_receipt(step: str, receipt_hash: str) -> None:
            await db.record_chain_payout_receipt(deal_code, step, receipt_hash)
        try:
            nft_tx, ton_tx, fee_tx = await ton_service.execute_atomic_payout(
                claimed, on_step=persist_payout_step, on_receipt=persist_payout_receipt
            )
            completed = await db.complete_deal_payouts(deal_code, nft_tx, ton_tx, fee_tx)
            if completed:
                await notify_deal_users(
                    completed,
                    f"🎉 <b>Сделка {deal_code} успешно завершена!</b>\n\n"
                    f"• NFT передан покупателю\n"
                    f"• {completed['price_ton']} TON отправлено продавцу",
                )
            else:
                await db.mark_chain_payout_manual_review(
                    deal_code, "All payout sends returned but deal finalization did not commit"
                )
        except Exception as exc:
            logger.exception("Chain payout needs manual reconciliation for %s", deal_code)
            await db.mark_chain_payout_manual_review(deal_code, str(exc))
            await notify_deal_users(
                claimed,
                f"⚠️ Выплата по сделке {deal_code} требует ручной сверки. "
                "Не повторяйте перевод вручную до проверки транзакций.",
            )


async def process_nft_refund_jobs() -> None:
    """Broadcast queued NFT returns from the isolated worker, never from HTTP."""
    await db.mark_stale_nft_refunds_for_review(stale_minutes=5)
    if not settings.WALLET_CUSTODY_ENABLED or not settings.PAYOUT_AUTOMATION_ENABLED:
        return
    jobs = await db.list_pending_nft_refunds(limit=20)
    for job in jobs:
        deal_code = job["deal_code"]
        claimed = await db.claim_nft_refund_job(deal_code)
        if not claimed:
            continue
        try:
            if not await ton_service.is_nft_owned_by_escrow(claimed["nft_address"]):
                raise RuntimeError("Escrow NFT ownership could not be verified before refund")
            tx_hash = await ton_service.transfer_nft(
                claimed["nft_address"], claimed["seller_wallet"]
            )
            await db.record_nft_refund_submission(deal_code, tx_hash)
            receipt_hash = await ton_service.verify_nft_transfer_received(
                claimed["nft_address"],
                claimed["seller_wallet"],
                expected_previous_owner=ton_service.escrow_address,
            )
            updated = await db.mark_nft_returned(deal_code, tx_hash, receipt_hash)
            if not updated:
                raise RuntimeError("Refund transaction was sent but DB finalization failed")
            await notify_deal_users(
                updated, f"↩️ <b>NFT по сделке {deal_code} возвращён продавцу.</b>"
            )
        except Exception as exc:
            logger.exception("NFT refund requires manual review for %s", deal_code)
            await db.mark_refund_manual_review(deal_code, str(exc))
            await notify_deal_users(
                claimed,
                f"⚠️ Возврат NFT по сделке {deal_code} требует ручной проверки. "
                "Повторная отправка автоматически не выполняется.",
            )


async def process_wallet_payout_jobs() -> None:
    await db.mark_stale_wallet_payouts_for_review(stale_minutes=5)
    if not settings.WALLET_CUSTODY_ENABLED or not settings.PAYOUT_AUTOMATION_ENABLED:
        return
    jobs = await db.list_wallet_payout_jobs(limit=20)
    for deal in jobs:
        deal_code = deal["deal_code"]
        if deal.get("payout_state") == "pending":
            claimed = await db.claim_wallet_nft_payout(deal_code)
            if not claimed:
                continue
            try:
                if not await ton_service.is_nft_owned_by_escrow(deal["nft_address"]):
                    raise RuntimeError("NFT is no longer owned by escrow wallet")
                nft_tx = await ton_service.transfer_nft(deal["nft_address"], deal["buyer_wallet"])
                await db.record_wallet_nft_submission(deal_code, nft_tx)
                receipt_hash = await ton_service.verify_nft_transfer_received(
                    deal["nft_address"],
                    deal["buyer_wallet"],
                    expected_previous_owner=ton_service.escrow_address,
                )
                await db.mark_wallet_nft_sent(deal_code, receipt_hash)
            except Exception as exc:
                logger.exception("Internal wallet NFT payout needs manual review for %s", deal_code)
                await db.mark_wallet_payout_manual_review(deal_code, str(exc))
                await notify_deal_users(
                    deal,
                    f"⚠️ Выплата NFT по сделке {deal_code} требует ручной проверки гарантом. Средства покупателя остаются в резерве."
                )
                continue

        elif deal.get("payout_state") == "nft_sent":
            try:
                completed = await db.settle_wallet_deal(deal_code)
                if completed:
                    await notify_deal_users(
                        completed,
                        f"🎉 Сделка {deal_code} завершена! NFT передан покупателю, TON продавца зачислен на внутренний баланс."
                    )
            except Exception:
                logger.exception("Internal wallet settlement needs reconciliation for %s", deal_code)


async def process_wallet_withdrawal_jobs() -> None:
    # Convert abandoned in-flight attempts to manual review even if automation was disabled after restart.
    await wallet_service.mark_stale_withdrawals_for_review()
    # Mainnet and testnet payouts are both opt-in. Approval alone never broadcasts funds.
    if not settings.WALLET_CUSTODY_ENABLED or not settings.PAYOUT_AUTOMATION_ENABLED:
        return
    jobs = await wallet_service.list_approved_withdrawals(limit=10)
    for job in jobs:
        claimed = await wallet_service.claim_withdrawal(job["id"])
        if not claimed:
            continue
        submitted_tx_hash = None
        try:
            amount_ton = Decimal(str(claimed["amount_ton"]))
            comment = f"SnapDeal withdrawal #{claimed['id']}"
            submitted_tx_hash = await ton_service.transfer_ton(
                destination_wallet=claimed["destination_wallet"],
                amount_ton=amount_ton,
                comment=comment,
            )
            # Persist the broadcast identifier immediately so a process crash during
            # recipient indexing still leaves enough evidence for manual recovery.
            await wallet_service.record_withdrawal_submission(
                claimed["id"], submitted_tx_hash
            )
            # A submitted hash is not settlement evidence: require the exact inbound
            # transfer and a finalized trace before releasing the user's locked balance.
            verified_tx_hash = await ton_service.verify_ton_transfer_received(
                claimed["destination_wallet"],
                amount_ton,
                comment,
                expected_sender=ton_service.escrow_address,
            )
            await wallet_service.mark_withdrawal_paid(
                claimed["id"], None, verified_tx_hash, from_worker=True
            )
            logger.info("Wallet withdrawal %s broadcast and recorded", claimed["id"])
        except Exception as exc:
            logger.exception("Withdrawal %s requires manual reconciliation", claimed["id"])
            review_note = str(exc)
            if submitted_tx_hash:
                review_note = f"{review_note}; submitted transaction hash: {submitted_tx_hash}"
            await wallet_service.mark_withdrawal_manual_review(claimed["id"], review_note)


async def watcher_loop(stop_event: asyncio.Event) -> None:
    logger.info("Blockchain watcher started")
    while not stop_event.is_set():
        try:
            await ingest_low_level_ton_transactions()
            await refresh_pending_ton_trace_evidence()
            await refresh_pending_nft_owner_evidence()
            await process_chain_payout_jobs()
            await process_nft_refund_jobs()
            await process_wallet_payout_jobs()
            await process_wallet_withdrawal_jobs()
            expired_deals = await db.cancel_or_expire_deals()
            for d in expired_deals:
                if d["status"] == "cancelled":
                    await notify_deal_users(
                        d,
                        f"⏰ <b>Сделка {d['deal_code']} отменена по таймеру</b> (20 мин истекли).",
                    )
                elif d["status"] == "awaiting_nft_return":
                    await notify_deal_users(
                        d,
                        f"⏰ <b>Время оплаты по сделке {d['deal_code']} истекло.</b>\n"
                        f"Продавец может забрать свой NFT обратно в Mini App в 1 клик.",
                    )
        except Exception as exc:
            logger.exception("Watcher iteration error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=8.0)
        except asyncio.TimeoutError:
            pass
