import asyncio
import logging
import re
from decimal import Decimal
from app.config import settings
from app.database import db
from app.ton_service import ton_service, addresses_equal, normalize_ton_address, NANO
from app.bot import notify_deal_users
from app.wallet_service import wallet_service

logger = logging.getLogger("snapdeal.worker")

DEAL_CODE_RE = re.compile(r"SD-[A-Z0-9]{6}", re.IGNORECASE)


async def process_blockchain_events() -> None:
    events = await ton_service.fetch_escrow_events(limit=100)
    escrow_addr = ton_service.escrow_address
    if not events or not escrow_addr:
        return

    for event in reversed(events):
        if event.get("in_progress"):
            continue
        event_id = str(event.get("event_id") or "")
        if not event_id or await db.is_tx_processed(event_id):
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
                    if settings.TON_NETWORK.lower() != "testnet" and not settings.WALLET_CUSTODY_ENABLED:
                        logger.warning("Ignoring wallet deposit while mainnet custody is disabled")
                        continue
                    amount_nano = Decimal(str(ton_transfer.get("amount") or "0"))
                    amount_ton = amount_nano / NANO
                    sender = (ton_transfer.get("sender") or {}).get("address")
                    try:
                        credited = await wallet_service.credit_deposit(
                            unique_tx_id, deposit_match.group(0), sender or "", amount_ton
                        )
                        if credited:
                            logger.info("Wallet deposit credited: user=%s amount=%s TON", credited["user_id"], credited["credited_ton"])
                    except Exception:
                        logger.exception("Wallet deposit processing failed for tx %s", unique_tx_id)
                    continue

                match = DEAL_CODE_RE.search(comment)
                if not match:
                    continue

                deal_code = match.group(0).upper()
                amount_nano = Decimal(str(ton_transfer.get("amount") or "0"))
                amount_ton = (amount_nano / NANO).quantize(Decimal("0.0001"))

                # A matching deal code is not enough: only the registered buyer may fund it.
                sender = (ton_transfer.get("sender") or {}).get("address")
                candidate = await db.get_deal(deal_code)
                if not candidate or not addresses_equal(sender, candidate.get("buyer_wallet")):
                    logger.warning("Ignoring payment for %s from unexpected sender %s", deal_code, sender)
                    continue

                deal = await db.mark_deal_paid(deal_code, unique_tx_id, amount_ton)
                if deal:
                    logger.info("Payment received for deal %s (%s TON)", deal_code, amount_ton)
                    await notify_deal_users(
                        deal,
                        f"💰 <b>Оплата получена!</b>\n\n"
                        f"Сделка: <code>{deal_code}</code>\n"
                        f"Запускаем автоматическую отправку NFT покупателю и TON продавцу...",
                    )
                    if settings.TON_NETWORK.lower() != "testnet" and not settings.PAYOUT_AUTOMATION_ENABLED:
                        logger.warning("Mainnet payout automation disabled for deal %s; funds remain on escrow for manual reconciliation", deal_code)
                        await notify_deal_users(
                            deal,
                            f"🛡️ Оплата по сделке {deal_code} подтверждена. Выплата временно удерживается для ручной проверки гарантом."
                        )
                        continue
                    try:
                        nft_tx, ton_tx, fee_tx = await ton_service.execute_atomic_payout(deal)
                        completed = await db.complete_deal_payouts(deal_code, nft_tx, ton_tx, fee_tx)
                        if completed:
                            await notify_deal_users(
                                completed,
                                f"🎉 <b>Сделка {deal_code} успешно завершена!</b>\n\n"
                                f"• NFT отправлен на кошелёк покупателя\n"
                                f"• Выплата {completed['price_ton']} TON отправлена продавцу",
                            )
                    except Exception as payout_exc:
                        logger.exception("Payout failed for deal %s: %s", deal_code, payout_exc)


async def watcher_loop(stop_event: asyncio.Event) -> None:
    logger.info("Blockchain watcher started")
    while not stop_event.is_set():
        try:
            await process_blockchain_events()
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
