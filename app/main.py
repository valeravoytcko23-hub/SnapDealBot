import asyncio
import logging
import pathlib
from contextlib import asynccontextmanager
from decimal import Decimal
from fastapi import FastAPI, Depends, HTTPException, Query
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("snapdeal.main")

FRONTEND_DIR = pathlib.Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    ton_service.init_wallet()
    stop_event = asyncio.Event()
    tasks = [asyncio.create_task(watcher_loop(stop_event), name="ton-watcher")]
    if bot and settings.ENABLE_TELEGRAM_POLLING:
        await bot.delete_webhook(drop_pending_updates=False)
        tasks.append(asyncio.create_task(dp.start_polling(bot), name="telegram-polling"))
    logger.info("SnapDeal service started")
    try:
        yield
    finally:
        stop_event.set()
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if bot: await bot.session.close()
        await db.close()


app = FastAPI(title="SnapDeal TON NFT Escrow", lifespan=lifespan)

class WalletBindRequest(BaseModel):
    wallet_address: str = Field(..., min_length=10, max_length=128)


class CreateDealRequest(BaseModel):
    creator_role: str = Field(..., pattern="^(seller|buyer)$")
    creator_wallet: str = Field(..., min_length=10, max_length=128)
    nft_address: str = Field(..., min_length=10, max_length=256)
    price_ton: Decimal = Field(..., gt=Decimal("0.01"))
    terms_note: str | None = Field(default=None, max_length=500)


class JoinDealRequest(BaseModel):
    wallet_address: str = Field(..., min_length=10, max_length=128)


class AIChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)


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
    return {"status": "ok", "service": "snapdeal", "network": settings.TON_NETWORK,
            "escrow_configured": bool(ton_service.escrow_address),
            "ai_relay_configured": bool(settings.AI_RELAY_URL and settings.AI_RELAY_SECRET)}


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
    return {
        "user": user,
        "config": {
            "network": settings.TON_NETWORK,
            "escrow_wallet": ton_service.escrow_address,
            "commission_percent": str(settings.COMMISSION_PERCENT),
            "min_commission_ton": str(settings.MIN_COMMISSION_TON),
            "gas_reserve_ton": str(settings.GAS_RESERVE_TON),
            "step_timeout_minutes": settings.STEP_TIMEOUT_MINUTES,
            "bot_username": settings.BOT_USERNAME,
        },
    }


@app.post("/api/wallet")
async def api_bind_wallet(payload: WalletBindRequest, tg_user: dict = Depends(get_current_tg_user)):
    user = await db.set_user_wallet(int(tg_user["id"]), payload.wallet_address.strip())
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
    if settings.TON_NETWORK.lower() == "mainnet":
        raise HTTPException(status_code=503, detail="Mainnet trading is disabled: payout recovery and reconciliation are not production-ready")
    if not ton_service.escrow_address or not settings.FEE_WALLET or not settings.TONAPI_KEY:
        raise HTTPException(status_code=503, detail="TON escrow wallet, fee wallet and TON API key must be configured")
    user_id = int(tg_user["id"])
    await db.upsert_user(
        user_id=user_id,
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name"),
        wallet_address=payload.creator_wallet.strip(),
    )
    try:
        nft_info = await ton_service.get_nft_info(payload.nft_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    ai_res = await ai_service.analyze_nft_and_terms(
        nft_info=nft_info,
        price_ton=str(payload.price_ton),
        terms_note=payload.terms_note,
    )
    deal = await db.create_deal(
        creator_id=user_id,
        creator_role=payload.creator_role,
        creator_wallet=payload.creator_wallet.strip(),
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
    user_id = int(tg_user["id"])
    is_participant = user_id in (deal.get("creator_id"), deal.get("seller_id"), deal.get("buyer_id"))
    # A non-participant may only view a newly-created invitation in order to join it.
    if not is_participant and deal.get("status") != "created":
        raise HTTPException(status_code=403, detail="Вы не являетесь участником сделки")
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
    if settings.TON_NETWORK.lower() == "mainnet":
        raise HTTPException(status_code=503, detail="Mainnet trading is disabled: payout recovery and reconciliation are not production-ready")
    user_id = int(tg_user["id"])
    await db.upsert_user(
        user_id=user_id,
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name"),
        wallet_address=payload.wallet_address.strip(),
    )
    try:
        deal = await db.join_deal(deal_code, user_id, payload.wallet_address.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await notify_deal_users(
        deal,
        f"🤝 <b>Второй участник подключился к сделке {deal['deal_code']}!</b>\n"
        f"Продавец может отправить NFT в сейф гаранта. Таймер: {settings.STEP_TIMEOUT_MINUTES} минут.",
    )
    return {"deal": serialize_deal(deal)}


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
    if settings.TON_NETWORK.lower() == "mainnet":
        raise HTTPException(status_code=503, detail="Mainnet refunds are paused pending verified on-chain recovery procedures")
    user_id = int(tg_user["id"])
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    claimed = await db.claim_refund(deal_code, user_id)
    if not claimed:
        raise HTTPException(status_code=409, detail="Возврат уже выполняется или недоступен")
    deal = claimed
    owned = await ton_service.is_nft_owned_by_escrow(deal["nft_address"])
    if not owned:
        await db.release_refund_claim(deal_code)
        raise HTTPException(status_code=400, detail="NFT не найден на кошельке гаранта")
    try:
        tx_hash = await ton_service.transfer_nft(deal["nft_address"], deal["seller_wallet"])
    except Exception:
        logger.exception("Refund transfer outcome uncertain for %s; keeping refund lock", deal_code)
        raise HTTPException(status_code=503, detail="Результат возврата требует ручной проверки; повторная отправка заблокирована")
    updated = await db.mark_nft_returned(deal_code, tx_hash)
    if updated:
        await notify_deal_users(
            updated,
            f"↩️ <b>NFT по сделке {updated['deal_code']} возвращён продавцу.</b>",
        )
        return {"deal": serialize_deal(updated)}
    raise HTTPException(status_code=400, detail="Не удалось обновить статус возврата")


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
        raise HTTPException(status_code=403, detail="Вы не являетесь участником сделки")

    role = "participant"
    if user_id == deal.get("seller_id"):
        role = "seller"
    elif user_id == deal.get("buyer_id"):
        role = "buyer"

    await db.add_deal_message(deal_code, user_id, role, payload.message)
    history = await db.get_deal_messages(deal_code)
    reply = await ai_service.deal_assistant_reply(deal, history, payload.message)
    await db.add_deal_message(deal_code, None, "ai", reply)
    return {"reply": reply}


app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))
