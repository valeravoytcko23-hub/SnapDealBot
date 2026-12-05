import asyncio
import logging
from html import escape as html_escape
import pathlib
from urllib.parse import urlsplit
from contextlib import asynccontextmanager
from decimal import Decimal
from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import settings
from app.database import db
from app.security import get_current_tg_user
from app.ton_service import ton_service
from app.ai_service import ai_service
from app.bot import bot, dp, notify_deal_users
from app.worker import watcher_loop
from app.wallet_service import wallet_service
from app.ton_service import normalize_ton_address

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("snapdeal.main")

FRONTEND_DIR = pathlib.Path(__file__).resolve().parent.parent / "frontend"


async def _run_with_postgres_lock(lock_id: int, name: str, runner) -> None:
    """Hold a session advisory lock for the full lifetime of a singleton process."""
    if db.pool is None:
        raise RuntimeError("Database pool is not initialized")
    async with db.pool.acquire() as conn:
        acquired = await conn.fetchval("SELECT pg_try_advisory_lock($1)", lock_id)
        if not acquired:
            logger.warning("%s is already active in another application replica", name)
            return
        try:
            logger.info("%s acquired singleton lock", name)
            await runner()
        finally:
            await conn.fetchval("SELECT pg_advisory_unlock($1)", lock_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    wallet_service.bind(db.pool)
    ton_service.init_wallet()

    stop_event = asyncio.Event()

    async def run_watcher():
        await _run_with_postgres_lock(
            734829105, "blockchain-watcher", lambda: watcher_loop(stop_event)
        )

    watcher_task = asyncio.create_task(run_watcher())
    polling_task = None
    if bot:
        async def run_telegram_polling():
            async def poll():
                await bot.delete_webhook(drop_pending_updates=True)
                await dp.start_polling(bot)
            await _run_with_postgres_lock(734829106, "telegram-polling", poll)
        polling_task = asyncio.create_task(run_telegram_polling())

    logger.info("SnapDeal service started")
    try:
        yield
    finally:
        stop_event.set()
        tasks = [watcher_task]
        if polling_task:
            tasks.append(polling_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await db.close()


app = FastAPI(title="SnapDeal TON NFT Escrow", lifespan=lifespan)

def _cors_origins() -> list[str]:
    configured = [item.strip() for item in settings.CORS_ALLOWED_ORIGINS.split(",") if item.strip()]
    webapp = urlsplit(settings.WEBAPP_URL)
    if webapp.scheme and webapp.netloc:
        configured.append(f"{webapp.scheme}://{webapp.netloc}")
    return sorted({origin.rstrip("/") for origin in configured if origin != "*"})

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Telegram-Init-Data"],
)


class WalletBindRequest(BaseModel):
    wallet_address: str = Field(..., min_length=10, max_length=128)


class CreateDealRequest(BaseModel):
    creator_role: str = Field(..., pattern="^(seller|buyer)$")
    creator_wallet: str = Field(..., min_length=10, max_length=128)
    nft_address: str = Field(..., min_length=10, max_length=256)
    price_ton: Decimal = Field(..., gt=Decimal("0.01"), max_digits=18, decimal_places=6)
    terms_note: str | None = Field(default=None, max_length=500)


class JoinDealRequest(BaseModel):
    wallet_address: str = Field(..., min_length=10, max_length=128)


class AIChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)


class DealMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)


class WalletDepositRequest(BaseModel):
    amount_ton: Decimal = Field(..., ge=Decimal("0.000000001"), max_digits=18, decimal_places=9)


class WalletWithdrawRequest(BaseModel):
    amount_ton: Decimal = Field(..., gt=Decimal("0"), max_digits=18, decimal_places=9)
    destination_wallet: str = Field(..., min_length=10, max_length=128)


class DisputeRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=2000)


class AdminNoteRequest(BaseModel):
    note: str = Field(default="", max_length=500)


class AdminPaidRequest(BaseModel):
    tx_hash: str = Field(..., min_length=8, max_length=256)


class AdminDisputeResolution(BaseModel):
    decision: str = Field(..., pattern="^(continue|return_to_seller)$")
    resolution: str = Field(..., min_length=10, max_length=2000)


def require_admin(tg_user: dict) -> int:
    allowed = {int(x.strip()) for x in settings.ADMIN_TG_IDS.split(",") if x.strip().isdigit()}
    user_id = int(tg_user["id"])
    if user_id not in allowed:
        raise HTTPException(status_code=403, detail="Доступ только для администратора")
    return user_id


def serialize_deal(deal: dict) -> dict:
    out = {}
    for k, v in deal.items():
        if isinstance(v, Decimal):
            out[k] = str(v)
        elif hasattr(v, "isoformat"):
            out[k] = v.isoformat()
        else:
            out[k] = v
    out["escrow_wallet"] = ton_service.escrow_address
    out["tonviewer_url"] = settings.tonviewer_base_url
    out["bot_username"] = settings.BOT_USERNAME
    return out


@app.get("/health")
async def health():
    if db.pool is None:
        return JSONResponse({"status": "not_ready", "dependency": "database"}, status_code=503)
    try:
        async with db.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:
        logger.exception("Readiness check failed")
        return JSONResponse({"status": "not_ready", "dependency": "database"}, status_code=503)
    return {"status": "ok", "network": settings.TON_NETWORK}


@app.get("/tonconnect-manifest.json")
async def tonconnect_manifest():
    base = settings.WEBAPP_URL.rstrip("/")
    return JSONResponse(
        {
            "url": base,
            "name": "SnapDeal — TON NFT Escrow",
            "iconUrl": f"{base}/static/icon.svg",
        }
    )


@app.get("/api/me")
async def api_me(tg_user: dict = Depends(get_current_tg_user)):
    user = await db.upsert_user(
        user_id=int(tg_user["id"]),
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name"),
    )
    wallet_summary = await wallet_service.summary(int(tg_user["id"]))
    user["vip_tier"] = wallet_summary["vip_tier"]
    vip_discount = {
        "silver": settings.VIP_SILVER_DISCOUNT_PERCENT,
        "gold": settings.VIP_GOLD_DISCOUNT_PERCENT,
        "platinum": settings.VIP_PLATINUM_DISCOUNT_PERCENT,
    }.get(wallet_summary["vip_tier"], Decimal("0"))
    return {
        "user": user,
        "config": {
            "network": settings.TON_NETWORK,
            "vip_tier": wallet_summary["vip_tier"],
            "vip_discount_percent": str(vip_discount),
            "wallet_min_deposit_ton": str(settings.WALLET_MIN_DEPOSIT_TON),
            "wallet_min_withdraw_ton": str(settings.WALLET_MIN_WITHDRAW_TON),
            "wallet_custody_enabled": settings.WALLET_CUSTODY_ENABLED,
            "payout_automation_enabled": settings.PAYOUT_AUTOMATION_ENABLED,
            "escrow_wallet": ton_service.escrow_address,
            "commission_percent": str(settings.COMMISSION_PERCENT),
            "min_commission_ton": str(settings.MIN_COMMISSION_TON),
            "large_deal_commission_threshold_ton": str(settings.LARGE_DEAL_COMMISSION_THRESHOLD_TON),
            "large_deal_commission_percent": str(settings.LARGE_DEAL_COMMISSION_PERCENT),
            "gas_reserve_ton": str(settings.GAS_RESERVE_TON),
            "step_timeout_minutes": settings.STEP_TIMEOUT_MINUTES,
            "bot_username": settings.BOT_USERNAME,
        },
    }


@app.post("/api/wallet")
async def api_bind_wallet(payload: WalletBindRequest, tg_user: dict = Depends(get_current_tg_user)):
    try:
        address = normalize_ton_address(payload.wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    user = await db.set_user_wallet(int(tg_user["id"]), address)
    return {"user": user}


@app.get("/api/nft/check")
async def api_check_nft(
    address: str = Query(..., min_length=10),
    price_ton: str = Query(default="1.0"),
    tg_user: dict = Depends(get_current_tg_user),
):
    try:
        nft_info = await ton_service.get_nft_info(address)
        ai_res = await ai_service.analyze_nft_and_terms(nft_info, price_ton, None)
        return {"nft": nft_info, "ai": ai_res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("NFT check error: %s", exc)
        raise HTTPException(status_code=502, detail="Не удалось получить данные NFT из TON API")


@app.get("/api/deals")
async def api_my_deals(tg_user: dict = Depends(get_current_tg_user)):
    deals = await db.list_user_deals(int(tg_user["id"]))
    return {"deals": [serialize_deal(d) for d in deals]}


@app.post("/api/deals")
async def api_create_deal(payload: CreateDealRequest, tg_user: dict = Depends(get_current_tg_user)):
    user_id = int(tg_user["id"])
    try:
        creator_wallet = normalize_ton_address(payload.creator_wallet)
        nft_address = normalize_ton_address(payload.nft_address)
        nft_info = await ton_service.get_nft_info(nft_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await db.upsert_user(
        user_id=user_id,
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name"),
        wallet_address=creator_wallet,
    )

    ai_res = await ai_service.analyze_nft_and_terms(
        nft_info=nft_info,
        price_ton=str(payload.price_ton),
        terms_note=payload.terms_note,
    )
    deal = await db.create_deal(
        creator_id=user_id,
        creator_role=payload.creator_role,
        creator_wallet=creator_wallet,
        nft_info=nft_info,
        price_ton=payload.price_ton,
        terms_note=payload.terms_note,
        ai_result=ai_res,
    )
    return {"deal": serialize_deal(deal)}


@app.get("/api/deals/{deal_code}")
async def api_get_deal(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    is_participant = int(tg_user["id"]) in (deal.get("creator_id"), deal.get("seller_id"), deal.get("buyer_id"))
    messages = await db.get_deal_messages(deal_code) if is_participant else []
    return {
        "deal": serialize_deal(deal),
        "messages": [
            {
                "id": m["id"],
                "sender_role": m["sender_role"],
                "message": m["message"],
                "created_at": m["created_at"].isoformat(),
            }
            for m in messages
        ],
    }


@app.post("/api/deals/{deal_code}/join")
async def api_join_deal(
    deal_code: str,
    payload: JoinDealRequest,
    tg_user: dict = Depends(get_current_tg_user),
):
    user_id = int(tg_user["id"])
    try:
        wallet_address = normalize_ton_address(payload.wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await db.upsert_user(
        user_id=user_id,
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name"),
        wallet_address=wallet_address,
    )
    try:
        deal = await db.join_deal(deal_code, user_id, wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await notify_deal_users(
        deal,
        f"🤝 <b>Второй участник подключился к сделке {deal['deal_code']}!</b>\n"
        f"Продавец может отправить NFT в сейф гаранта. Таймер: {settings.STEP_TIMEOUT_MINUTES} минут.",
    )
    return {"deal": serialize_deal(deal)}



@app.post("/api/deals/{deal_code}/pay-from-wallet")
async def api_pay_deal_from_wallet(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    if settings.TON_NETWORK.lower() != "testnet" and not settings.WALLET_CUSTODY_ENABLED:
        raise HTTPException(status_code=503, detail="Внутренние платежи на Mainnet пока отключены")
    try:
        deal = await db.reserve_wallet_deal_payment(deal_code, int(tg_user["id"]))
        await notify_deal_users(
            deal,
            f"💎 Покупатель зарезервировал {deal['total_buyer_ton']} TON из внутреннего баланса. Гарант передаёт NFT."
        )
        return {"deal": serialize_deal(deal)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/deals/{deal_code}/cancel")
async def api_cancel_deal(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    try:
        deal = await db.cancel_deal_by_user(deal_code, int(tg_user["id"]))
        await notify_deal_users(deal, f"❌ Сделка <code>{deal['deal_code']}</code> отменена участником.")
        return {"deal": serialize_deal(deal)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/deals/{deal_code}/refund-nft")
async def api_refund_nft(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    user_id = int(tg_user["id"])
    existing = await db.get_deal(deal_code)
    if not existing:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    if existing.get("seller_id") != user_id:
        raise HTTPException(status_code=403, detail="Вернуть NFT может только продавец")

    deal = await db.claim_nft_refund(deal_code, user_id)
    if not deal:
        raise HTTPException(status_code=409, detail="Возврат уже выполняется или недоступен для этой сделки")

    try:
        if not await ton_service.is_nft_owned_by_escrow(deal["nft_address"]):
            await db.mark_refund_manual_review(deal_code, "Escrow ownership could not be confirmed")
            raise HTTPException(status_code=409, detail="Не удалось подтвердить владение NFT; сделка отправлена на ручную проверку")
        tx_hash = await ton_service.transfer_nft(deal["nft_address"], deal["seller_wallet"])
        updated = await db.mark_nft_returned(deal_code, tx_hash)
        if not updated:
            await db.mark_refund_manual_review(deal_code, "Transfer submitted but DB finalization failed")
            raise HTTPException(status_code=409, detail="Перевод отправлен, требуется ручная сверка")
        await notify_deal_users(updated, f"↩️ <b>NFT по сделке {updated['deal_code']} возвращён продавцу.</b>")
        return {"deal": serialize_deal(updated)}
    except HTTPException:
        raise
    except Exception as exc:
        # A timeout can occur after broadcast; keep the claim closed to prevent duplicate sends.
        logger.exception("NFT refund requires manual reconciliation for %s", deal_code)
        await db.mark_refund_manual_review(deal_code, str(exc))
        raise HTTPException(status_code=502, detail="Результат перевода не подтверждён; сделка отправлена на ручную сверку")


@app.post("/api/deals/{deal_code}/messages")
async def api_send_deal_message(
    deal_code: str,
    payload: DealMessageRequest,
    tg_user: dict = Depends(get_current_tg_user),
):
    user_id = int(tg_user["id"])
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    if user_id not in (deal.get("creator_id"), deal.get("seller_id"), deal.get("buyer_id")):
        raise HTTPException(status_code=403, detail="Писать в чат могут только участники сделки")
    if deal["status"] in ("completed", "cancelled", "refunded"):
        raise HTTPException(status_code=409, detail="Чат закрыт вместе со сделкой")
    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Сообщение не может быть пустым")
    role = "participant"
    if user_id == deal.get("seller_id"):
        role = "seller"
    elif user_id == deal.get("buyer_id"):
        role = "buyer"
    saved = await db.add_deal_message(deal_code, user_id, role, message)
    await notify_deal_users(
        deal,
        f"💬 Новое сообщение от {'продавца' if role == 'seller' else 'покупателя'} "
        f"по сделке <code>{html_escape(deal['deal_code'])}</code>: "
        f"{html_escape(message[:300])}",
    )
    return {
        "message": {
            "id": saved["id"],
            "sender_id": saved["sender_id"],
            "sender_role": saved["sender_role"],
            "message": saved["message"],
            "created_at": saved["created_at"].isoformat(),
        }
    }


@app.post("/api/deals/{deal_code}/ai-chat")
async def api_deal_ai_chat(
    deal_code: str,
    payload: AIChatRequest,
    tg_user: dict = Depends(get_current_tg_user),
):
    user_id = int(tg_user["id"])
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    if user_id not in (deal.get("creator_id"), deal.get("seller_id"), deal.get("buyer_id")):
        raise HTTPException(status_code=403, detail="Доступ к чату есть только у участников сделки")

    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Сообщение не может быть пустым")
    role = "participant"
    if user_id == deal.get("seller_id"):
        role = "seller"
    elif user_id == deal.get("buyer_id"):
        role = "buyer"

    await db.add_deal_message(deal_code, user_id, f"{role}_ai", message)
    history = await db.get_deal_messages(deal_code)
    reply = await ai_service.deal_assistant_reply(deal, history, message)
    await db.add_deal_message(deal_code, None, "ai", reply)
    return {"reply": reply}



@app.get("/api/wallet")
async def api_wallet_summary(tg_user: dict = Depends(get_current_tg_user)):
    return {"wallet": await wallet_service.summary(int(tg_user["id"]))}


@app.get("/api/wallet/history")
async def api_wallet_history(tg_user: dict = Depends(get_current_tg_user)):
    return {"transactions": await wallet_service.history(int(tg_user["id"]))}


@app.post("/api/wallet/deposit-intent")
async def api_wallet_deposit_intent(payload: WalletDepositRequest, tg_user: dict = Depends(get_current_tg_user)):
    if settings.TON_NETWORK.lower() != "testnet" and not settings.WALLET_CUSTODY_ENABLED:
        raise HTTPException(status_code=503, detail="Приём реальных средств отключён до завершения проверки custody-настроек")
    if not ton_service.escrow_address:
        raise HTTPException(status_code=503, detail="Адрес приёма TON пока не настроен")
    try:
        intent = await wallet_service.create_deposit_intent(int(tg_user["id"]), payload.amount_ton)
        intent["address"] = ton_service.escrow_address
        return {"intent": intent}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/wallet/withdraw")
async def api_wallet_withdraw(payload: WalletWithdrawRequest, tg_user: dict = Depends(get_current_tg_user)):
    if settings.TON_NETWORK.lower() != "testnet" and not settings.WALLET_CUSTODY_ENABLED:
        raise HTTPException(status_code=503, detail="Вывод реальных средств отключён до завершения проверки custody-настроек")
    try:
        destination = normalize_ton_address(payload.destination_wallet)
        withdrawal = await wallet_service.request_withdrawal(int(tg_user["id"]), payload.amount_ton, destination)
        return {"withdrawal": withdrawal}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/referrals")
async def api_referrals(tg_user: dict = Depends(get_current_tg_user)):
    return {"referrals": await wallet_service.referral_summary(int(tg_user["id"]))}


@app.get("/api/admin/wallets/{user_id}/history")
async def api_admin_wallet_history(user_id: int, tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"transactions": await wallet_service.history(user_id, limit=100)}


@app.post("/api/deals/{deal_code}/dispute")
async def api_open_dispute(deal_code: str, payload: DisputeRequest, tg_user: dict = Depends(get_current_tg_user)):
    try:
        dispute = await wallet_service.open_dispute(deal_code, int(tg_user["id"]), payload.reason)
        return {"dispute": dispute}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def write_admin_audit(
    admin_id: int, action: str, target_type: str | None = None,
    target_id: str | None = None, reason: str | None = None,
) -> None:
    assert db.pool is not None
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO users(id) VALUES($1) ON CONFLICT(id) DO NOTHING",
                admin_id,
            )
            await conn.execute(
                """INSERT INTO admin_audit_log(admin_user_id, action, target_type, target_id, reason)
                   VALUES($1, $2, $3, $4, $5)""",
                admin_id, action, target_type, target_id, (reason or "")[:1000],
            )


@app.get("/api/admin/users")
async def api_admin_users(
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    tg_user: dict = Depends(get_current_tg_user),
):
    require_admin(tg_user)
    assert db.pool is not None
    term = q.strip()
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, username, first_name, wallet_address, vip_tier, deals_completed, created_at
               FROM users
               WHERE ($1 = '' OR id::text = $1 OR COALESCE(username,'') ILIKE '%' || $1 || '%'
                      OR COALESCE(wallet_address,'') ILIKE '%' || $1 || '%')
               ORDER BY created_at DESC LIMIT $2 OFFSET $3""",
            term, limit, offset,
        )
    return {"users": [
        {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(row).items()}
        for row in rows
    ]}


@app.get("/api/admin/deals")
async def api_admin_deals(
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    tg_user: dict = Depends(get_current_tg_user),
):
    require_admin(tg_user)
    assert db.pool is not None
    term = q.strip()
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT deal_code, status, seller_id, buyer_id, nft_address, price_ton, fee_ton,
                      payout_state, payout_error, created_at
               FROM deals
               WHERE ($1 = '' OR deal_code ILIKE '%' || $1 || '%'
                      OR nft_address ILIKE '%' || $1 || '%'
                      OR seller_id::text = $1 OR buyer_id::text = $1)
               ORDER BY created_at DESC LIMIT $2 OFFSET $3""",
            term, limit, offset,
        )
    return {"deals": [
        {k: (str(v) if isinstance(v, Decimal) else v.isoformat() if hasattr(v, "isoformat") else v)
         for k, v in dict(row).items()}
        for row in rows
    ]}


@app.get("/api/admin/audit")
async def api_admin_audit(
    limit: int = Query(default=100, ge=1, le=200),
    tg_user: dict = Depends(get_current_tg_user),
):
    require_admin(tg_user)
    assert db.pool is not None
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, admin_user_id, action, target_type, target_id, reason, created_at
               FROM admin_audit_log ORDER BY created_at DESC LIMIT $1""",
            limit,
        )
    return {"events": [
        {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(row).items()}
        for row in rows
    ]}


@app.get("/api/admin/overview")
async def api_admin_overview(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    overview = await wallet_service.admin_overview()
    assert db.pool is not None
    async with db.pool.acquire() as conn:
        overview.update({
            "total_users": overview.get("users", 0),
            "total_deals": await conn.fetchval("SELECT COUNT(*) FROM deals"),
            "active_deals": await conn.fetchval("SELECT COUNT(*) FROM deals WHERE status NOT IN ('completed','cancelled','refunded')"),
            "completed_deals": await conn.fetchval("SELECT COUNT(*) FROM deals WHERE status='completed'"),
            "gross_volume_ton": str(await conn.fetchval("SELECT COALESCE(SUM(price_ton),0) FROM deals WHERE status='completed'")),
            "fees_ton": str(await conn.fetchval("SELECT COALESCE(SUM(fee_ton),0) FROM deals WHERE status='completed'")),
            "wallet_liability_ton": str(Decimal(overview.get("user_available_ton", "0")) + Decimal(overview.get("user_locked_ton", "0"))),
            "pending_deposits": overview.get("pending_deposit_reviews", 0),
            "pending_withdrawals": overview.get("pending_withdrawals", 0),
            "pending_payouts": overview.get("pending_wallet_payouts", 0)
                + await conn.fetchval("SELECT COUNT(*) FROM deals WHERE payment_source='chain' AND status='paid' AND payout_state IN ('pending','sending','nft_sent','seller_paid','fee_paid','manual_review')"),
        })
    return {"overview": overview}


@app.get("/api/admin/withdrawals")
async def api_admin_withdrawals(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"withdrawals": await wallet_service.admin_withdrawals()}


@app.get("/api/admin/deposit-reviews")
async def api_admin_deposit_reviews(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"reviews": await wallet_service.admin_deposit_reviews()}


@app.post("/api/admin/deposit-reviews/{review_id}/credit")
async def api_admin_credit_deposit_review(review_id: int, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user)
    if settings.TON_NETWORK.lower() != "testnet" and not settings.WALLET_CUSTODY_ENABLED:
        raise HTTPException(status_code=503, detail="Зачисление в mainnet отключено до проверки custody-настроек")
    try:
        await wallet_service.credit_deposit_review(review_id, admin_id)
        await write_admin_audit(admin_id, "deposit_review_credit", "deposit_review", str(review_id))
        return {"status": "credited"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/withdrawals/{withdrawal_id}/approve")
async def api_admin_approve_withdrawal(withdrawal_id: int, payload: AdminNoteRequest, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user)
    try:
        await wallet_service.approve_withdrawal(withdrawal_id, admin_id, payload.note)
        await write_admin_audit(admin_id, "withdrawal_approve", "withdrawal", str(withdrawal_id), payload.note)
        return {"status": "approved"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@app.get("/api/admin/chain-payouts")
async def api_admin_chain_payouts(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"payouts": await db.list_chain_payouts_for_review()}

@app.get("/api/admin/refunds")
async def api_admin_refunds(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"refunds": await db.list_refunds_for_review()}


@app.get("/api/admin/disputes")
async def api_admin_disputes(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"disputes": await wallet_service.admin_disputes()}


@app.post("/api/admin/withdrawals/{withdrawal_id}/reject")
async def api_admin_reject_withdrawal(withdrawal_id: int, payload: AdminNoteRequest, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user)
    try:
        await wallet_service.reject_withdrawal(withdrawal_id, admin_id, payload.note)
        await write_admin_audit(admin_id, "withdrawal_reject", "withdrawal", str(withdrawal_id), payload.note)
        return {"status": "rejected"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/withdrawals/{withdrawal_id}/paid")
async def api_admin_mark_withdrawal_paid(withdrawal_id: int, payload: AdminPaidRequest, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user)
    try:
        await wallet_service.mark_withdrawal_paid(withdrawal_id, admin_id, payload.tx_hash)
        await write_admin_audit(admin_id, "withdrawal_mark_paid", "withdrawal", str(withdrawal_id), payload.tx_hash)
        return {"status": "paid"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))



@app.get("/api/admin/payouts")
async def api_admin_wallet_payouts(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user)
    return {"payouts": await db.admin_wallet_payouts()}


@app.post("/api/admin/payouts/{deal_code}/confirm-nft-sent")
async def api_admin_confirm_wallet_nft_sent(deal_code: str, payload: AdminPaidRequest, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user)
    try:
        await db.admin_confirm_wallet_nft_sent(deal_code, payload.tx_hash, admin_id)
        await write_admin_audit(admin_id, "wallet_payout_reconcile", "deal", deal_code, payload.tx_hash)
        return {"status": "reconciled", "note": "Сделка будет завершена внутренним ledger после сверки"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/disputes/{dispute_id}/resolve")
async def api_admin_resolve_dispute(dispute_id: int, payload: AdminDisputeResolution, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user)
    try:
        await wallet_service.resolve_dispute(dispute_id, admin_id, payload.decision, payload.resolution)
        await write_admin_audit(admin_id, "dispute_resolve", "dispute", str(dispute_id), payload.resolution)
        return {"status": "resolved", "decision": payload.decision}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/admin")
async def admin_index():
    return FileResponse(str(FRONTEND_DIR / "admin.html"))


@app.get("/")
async def index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))
