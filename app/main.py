import asyncio
import logging
import secrets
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
from app.ton_service import normalize_ton_address, addresses_equal
from app.wallet_proof import verify_ton_connect_proof

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("snapdeal.main")


# A PostgreSQL session lock prevents overlapping Render instances during deploys
# from polling Telegram with the same bot token at the same time.
TELEGRAM_POLLING_ADVISORY_LOCK_ID = 0x534E4150444C4C52
BLOCKCHAIN_WATCHER_ADVISORY_LOCK_ID = 0x534E415057415443


async def try_acquire_blockchain_watcher_lock(pool):
    """Return a connection holding the watcher lock, or None if another instance owns it."""
    connection = await pool.acquire()
    try:
        acquired = await connection.fetchval(
            "SELECT pg_try_advisory_lock($1)", BLOCKCHAIN_WATCHER_ADVISORY_LOCK_ID
        )
        if not acquired:
            await pool.release(connection)
            return None
        return connection
    except Exception:
        await pool.release(connection)
        raise


async def release_blockchain_watcher_lock(pool, connection) -> None:
    """Release the watcher session lock before returning its connection to the pool."""
    try:
        await connection.fetchval(
            "SELECT pg_advisory_unlock($1)", BLOCKCHAIN_WATCHER_ADVISORY_LOCK_ID
        )
    finally:
        await pool.release(connection)


async def blockchain_watcher_supervisor(stop_event: asyncio.Event) -> None:
    """Ensure only one free API instance consumes TON events and payout queues."""
    while not stop_event.is_set():
        lock_connection = None
        retry_delay = 5
        try:
            lock_connection = await try_acquire_blockchain_watcher_lock(db.pool)
            if lock_connection is None:
                logger.info("TON watcher is owned by another API instance; waiting")
            else:
                logger.info("TON watcher singleton lock acquired")
                await watcher_loop(stop_event)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("TON watcher supervisor failed; retrying shortly")
        finally:
            if lock_connection is not None:
                try:
                    await release_blockchain_watcher_lock(db.pool, lock_connection)
                except Exception:
                    logger.exception("Unable to release TON watcher lock cleanly")
        if not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=retry_delay)
            except asyncio.TimeoutError:
                pass


async def try_acquire_telegram_polling_lock(pool):
    """Return a connection holding the poller lock, or None when another instance owns it."""
    connection = await pool.acquire()
    try:
        acquired = await connection.fetchval(
            "SELECT pg_try_advisory_lock($1)", TELEGRAM_POLLING_ADVISORY_LOCK_ID
        )
        if not acquired:
            await pool.release(connection)
            return None
        return connection
    except Exception:
        await pool.release(connection)
        raise


async def release_telegram_polling_lock(pool, connection) -> None:
    """Release the session lock before returning its connection to the pool."""
    try:
        await connection.fetchval(
            "SELECT pg_advisory_unlock($1)", TELEGRAM_POLLING_ADVISORY_LOCK_ID
        )
    finally:
        await pool.release(connection)


async def telegram_polling_supervisor(stop_event: asyncio.Event) -> None:
    """Run one Telegram poller across overlapping API instances and retry transient failures."""
    while not stop_event.is_set():
        lock_connection = None
        retry_delay = 5
        try:
            lock_connection = await try_acquire_telegram_polling_lock(db.pool)
            if lock_connection is None:
                logger.info("Telegram polling is owned by another API instance; waiting")
            else:
                retry_delay = 10
                await bot.delete_webhook(drop_pending_updates=False)
                await dp.start_polling(
                    bot, handle_signals=False, close_bot_session=False
                )
                if not stop_event.is_set():
                    logger.warning("Telegram polling stopped; retrying shortly")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telegram polling failed; retrying shortly")
        finally:
            if lock_connection is not None:
                try:
                    await release_telegram_polling_lock(db.pool, lock_connection)
                except Exception:
                    logger.exception("Unable to release Telegram polling lock cleanly")
        if not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=retry_delay)
            except asyncio.TimeoutError:
                pass


FRONTEND_DIR = pathlib.Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Free-tier deployment is intentionally Testnet-only and read-only.
    # Refuse startup if a stale Render environment still points at Mainnet or
    # enables custody/payout flags; this process never loads signing material.
    if settings.TON_NETWORK.strip().lower() != "testnet":
        raise RuntimeError("Free-tier runtime is Testnet-only; set TON_NETWORK=testnet")
    if settings.WALLET_CUSTODY_ENABLED or settings.PAYOUT_AUTOMATION_ENABLED:
        raise RuntimeError("Free-tier runtime cannot enable wallet custody or payout automation")

    # Run exactly one API instance with Telegram polling and a read-only TON watcher.
    await db.connect()
    stop_event = asyncio.Event()
    watcher_task = None
    polling_task = None
    try:
        wallet_service.bind(db.pool)
        ton_service.init_client()
        if settings.API_BACKGROUND_TASKS_ENABLED:
            watcher_task = asyncio.create_task(blockchain_watcher_supervisor(stop_event))
            if bot:
                polling_task = asyncio.create_task(telegram_polling_supervisor(stop_event))
                logger.info("Telegram polling supervisor started in the web service")
            else:
                logger.warning("BOT_TOKEN is empty; Telegram polling is disabled")
        else:
            logger.info("API background consumers are disabled; dedicated worker owns polling and chain watcher")

        logger.info("SnapDeal API started")
        yield
    finally:
        stop_event.set()
        if watcher_task:
            watcher_task.cancel()
            await asyncio.gather(watcher_task, return_exceptions=True)
        if polling_task:
            try:
                await dp.stop_polling()
            except RuntimeError:
                pass
            polling_task.cancel()
            await asyncio.gather(polling_task, return_exceptions=True)
        if bot:
            await bot.session.close()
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


class WalletProofRequest(BaseModel):
    wallet_address: str = Field(..., min_length=10, max_length=128)
    network: str = Field(..., min_length=1, max_length=32)
    payload: str = Field(..., min_length=20, max_length=256)
    timestamp: int = Field(..., gt=0)
    domain: dict
    signature: str = Field(..., min_length=80, max_length=256)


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


class DealReviewRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


class DisputeRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=2000)


class DisputeMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class AdminNoteRequest(BaseModel):
    note: str = Field(default="", max_length=500)


class AdminPaidRequest(BaseModel):
    tx_hash: str = Field(..., min_length=8, max_length=256)


class AdminDisputeResolution(BaseModel):
    decision: str = Field(..., pattern="^(continue|return_to_seller)$")
    resolution: str = Field(..., min_length=10, max_length=2000)


def _admin_permissions(user_id: int) -> set[str]:
    # Legacy ADMIN_TG_IDS remains a superadmin-only bootstrap path.
    allowed = {int(x.strip()) for x in settings.ADMIN_TG_IDS.split(",") if x.strip().isdigit()}
    if user_id in allowed:
        return {"*"}
    try:
        role_map = __import__("json").loads(settings.ADMIN_ROLE_MAP or "{}")
    except (TypeError, ValueError):
        logger.error("ADMIN_ROLE_MAP is invalid JSON; denying role-based admin access")
        return set()
    if not isinstance(role_map, dict):
        return set()
    roles = role_map.get(str(user_id), [])
    if isinstance(roles, str):
        roles = [item.strip() for item in roles.split(",") if item.strip()]
    if not isinstance(roles, list):
        return set()
    permissions = set()
    role_permissions = {
        "finance": {"finance", "read"},
        "disputes": {"disputes", "read"},
        "support": {"read"},
        "operator": {"read"},
    }
    for role in roles:
        permissions.update(role_permissions.get(str(role).strip().lower(), set()))
    return permissions


def require_admin(tg_user: dict, permission: str = "read") -> int:
    user_id = int(tg_user["id"])
    permissions = _admin_permissions(user_id)
    if "*" not in permissions and permission not in permissions:
        raise HTTPException(status_code=403, detail="Недостаточно прав администратора")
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

def serialize_public_deal(deal: dict) -> dict:
    """Return only fields required to preview/join a deal to non-participants."""
    public_fields = {
        "deal_code", "creator_role", "nft_address", "collection_address",
        "nft_name", "nft_collection_name", "nft_image", "nft_verified",
        "price_ton", "fee_ton", "gas_reserve_ton", "total_buyer_ton",
        "terms_note", "ai_risk_score", "ai_risk_level", "ai_summary",
        "status", "step_expires_at", "created_at", "updated_at", "payout_state",
    }
    return serialize_deal({key: value for key, value in deal.items() if key in public_fields})


@app.get("/health")
async def health():
    """Readiness probe: report healthy only when the API can reach PostgreSQL."""
    if db.pool is None:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "reason": "database_pool_unavailable"},
        )
    try:
        async with db.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:
        logger.exception("Readiness check failed: PostgreSQL is unavailable")
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "reason": "database_unavailable"},
        )
    return {"status": "ok", "network": settings.TON_NETWORK, "escrow_wallet": ton_service.escrow_address}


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
    reputation = await db.get_user_reputation(int(tg_user["id"]))
    vip_discount = {
        "silver": settings.VIP_SILVER_DISCOUNT_PERCENT,
        "gold": settings.VIP_GOLD_DISCOUNT_PERCENT,
        "platinum": settings.VIP_PLATINUM_DISCOUNT_PERCENT,
    }.get(wallet_summary["vip_tier"], Decimal("0"))
    return {
        "user": user,
        "reputation": reputation,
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
            "gas_reserve_ton": str(settings.GAS_RESERVE_TON),
            "step_timeout_minutes": settings.STEP_TIMEOUT_MINUTES,
            "bot_username": settings.BOT_USERNAME,
        },
    }


@app.post("/api/wallet/proof/challenge")
async def api_wallet_proof_challenge(tg_user: dict = Depends(get_current_tg_user)):
    domain = urlsplit(settings.WEBAPP_URL).netloc
    if not domain:
        raise HTTPException(status_code=503, detail="TON Connect domain is not configured")
    challenge = secrets.token_urlsafe(32)
    await db.create_wallet_proof_challenge(int(tg_user["id"]), challenge, domain)
    return {"proof": {"payload": challenge, "domain": domain}}


@app.post("/api/wallet/proof/verify")
async def api_wallet_proof_verify(payload: WalletProofRequest, tg_user: dict = Depends(get_current_tg_user)):
    user_id = int(tg_user["id"])
    try:
        address = normalize_ton_address(payload.wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    challenge = await db.get_wallet_proof_challenge(user_id, payload.payload)
    if not challenge:
        raise HTTPException(status_code=401, detail="Wallet proof challenge is missing, expired or already used")
    expected_domain = urlsplit(settings.WEBAPP_URL).netloc
    expected_network = "-3" if settings.TON_NETWORK.lower() == "testnet" else "-239"
    if payload.network != expected_network:
        raise HTTPException(status_code=400, detail="TON wallet is connected to the wrong network")
    if challenge.get("domain") != expected_domain:
        raise HTTPException(status_code=401, detail="Wallet proof domain changed; request a new challenge")
    try:
        verify_ton_connect_proof(
            address=address, payload=payload.payload, timestamp=payload.timestamp,
            domain=payload.domain, expected_domain=expected_domain,
            signature_b64=payload.signature,
            public_key_hex=await ton_service.get_wallet_public_key(address),
        )
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=401, detail="TON wallet proof is invalid") from exc
    except Exception as exc:
        logger.exception("TON wallet proof verification provider error")
        raise HTTPException(status_code=502, detail="Не удалось проверить TON-кошелёк в сети") from exc
    if not await db.consume_wallet_proof_challenge(user_id, payload.payload):
        raise HTTPException(status_code=409, detail="Wallet proof challenge was already used")
    await db.upsert_user(user_id=user_id, username=tg_user.get("username"), first_name=tg_user.get("first_name"))
    user = await db.set_user_wallet(user_id, address)
    return {"verified": True, "user": user}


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
    try:
        allowed_collections = {
            normalize_ton_address(item.strip())
            for item in settings.NFT_ALLOWED_COLLECTIONS.split(",") if item.strip()
        }
    except ValueError as exc:
        logger.error("NFT_ALLOWED_COLLECTIONS contains an invalid TON address")
        raise HTTPException(status_code=503, detail="Список разрешённых NFT-коллекций настроен некорректно") from exc
    collection_address = nft_info.get("collection_address")
    try:
        normalized_collection = normalize_ton_address(collection_address) if collection_address else None
    except ValueError:
        normalized_collection = None
    if allowed_collections and normalized_collection not in allowed_collections:
        raise HTTPException(status_code=403, detail="Коллекция NFT не входит в список разрешённых")
    if settings.NFT_REQUIRE_VERIFIED and not nft_info.get("verified"):
        raise HTTPException(status_code=403, detail="NFT не подтверждён как проверенный TONAPI актив")
    linked_wallet = await db.get_user_wallet(user_id)
    if not linked_wallet or not addresses_equal(linked_wallet, creator_wallet):
        raise HTTPException(status_code=403, detail="Сначала подтвердите владение TON-кошельком через TON Connect")
    await db.upsert_user(user_id=user_id, username=tg_user.get("username"), first_name=tg_user.get("first_name"))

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
    visible_deal = serialize_deal(deal) if is_participant else serialize_public_deal(deal)
    review_context = await db.get_deal_review_context(deal_code, int(tg_user["id"])) if is_participant else None
    return {
        "deal": visible_deal,
        "review": review_context,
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
    linked_wallet = await db.get_user_wallet(user_id)
    if not linked_wallet or not addresses_equal(linked_wallet, wallet_address):
        raise HTTPException(status_code=403, detail="Сначала подтвердите владение TON-кошельком через TON Connect")
    await db.upsert_user(user_id=user_id, username=tg_user.get("username"), first_name=tg_user.get("first_name"))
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
    deal = await db.request_nft_refund(deal_code, user_id)
    if not deal:
        raise HTTPException(status_code=409, detail="Возврат уже запрошен или недоступен для этой сделки")
    await notify_deal_users(
        deal,
        f"↩️ Запрос возврата NFT по сделке {deal['deal_code']} принят. "
        "Гарант проверит владение и выполнит возврат в фоновом режиме.",
    )
    return {"status": "queued", "deal": serialize_deal(deal)}


@app.post("/api/deals/{deal_code}/review")
async def api_create_deal_review(
    deal_code: str,
    payload: DealReviewRequest,
    tg_user: dict = Depends(get_current_tg_user),
):
    try:
        result = await db.create_deal_review(
            deal_code, int(tg_user["id"]), payload.rating, payload.comment
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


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
        verified_wallet = await db.get_user_wallet(int(tg_user["id"]))
        if not verified_wallet or not addresses_equal(verified_wallet, destination):
            raise HTTPException(status_code=403, detail="Для вывода подтвердите владение кошельком и используйте привязанный адрес")
        withdrawal = await wallet_service.request_withdrawal(int(tg_user["id"]), payload.amount_ton, destination)
        return {"withdrawal": withdrawal}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/referrals")
async def api_referrals(tg_user: dict = Depends(get_current_tg_user)):
    return {"referrals": await wallet_service.referral_summary(int(tg_user["id"]))}


@app.get("/api/admin/wallets/{user_id}/history")
async def api_admin_wallet_history(user_id: int, tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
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


@app.get("/api/deals/{deal_code}/dispute/messages")
async def api_list_dispute_messages(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    try:
        messages = await wallet_service.list_dispute_messages(deal_code, int(tg_user["id"]))
        return {"messages": messages}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/deals/{deal_code}/dispute/messages")
async def api_add_dispute_message(deal_code: str, payload: DisputeMessageRequest, tg_user: dict = Depends(get_current_tg_user)):
    try:
        message = await wallet_service.add_dispute_message(deal_code, int(tg_user["id"]), payload.message)
        return {"message": message}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/admin/finance/reconciliation")
async def api_admin_finance_reconciliation(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"reconciliation": await wallet_service.finance_reconciliation()}


@app.get("/api/admin/audit-log")
async def api_admin_audit_log(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"events": await wallet_service.admin_audit_log()}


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
                """INSERT INTO admin_audit_log(admin_user_id, action, target_type, target_id, details)
                   VALUES($1, $2, $3, $4, jsonb_build_object('reason', $5::text))""",
                admin_id, action, target_type, target_id, (reason or "")[:1000],
            )


@app.get("/api/admin/session")
async def api_admin_session(tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "read")
    permissions = _admin_permissions(admin_id)
    return {
        "user_id": admin_id,
        "permissions": sorted(permissions),
        "is_superadmin": "*" in permissions,
    }


@app.get("/api/admin/users")
async def api_admin_users(
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    tg_user: dict = Depends(get_current_tg_user),
):
    require_admin(tg_user, "read")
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
    require_admin(tg_user, "read")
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
    require_admin(tg_user, "finance")
    assert db.pool is not None
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, admin_user_id, action, target_type, target_id,
                      COALESCE(details->>'reason', details::text, '') AS reason, created_at
               FROM admin_audit_log ORDER BY created_at DESC LIMIT $1""",
            limit,
        )
    return {"events": [
        {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(row).items()}
        for row in rows
    ]}


@app.get("/api/admin/overview")
async def api_admin_overview(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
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
            "wallet_liability_ton": str(Decimal(overview.get("user_available_ton") or "0") + Decimal(overview.get("user_locked_ton") or "0")),
            "pending_deposits": overview.get("pending_deposit_reviews", 0),
            "pending_withdrawals": overview.get("pending_withdrawals", 0),
            "pending_payouts": overview.get("pending_wallet_payouts", 0)
                + await conn.fetchval("SELECT COUNT(*) FROM deals WHERE payment_source='chain' AND status='paid' AND payout_state IN ('pending','sending','nft_sent','seller_paid','fee_paid','manual_review')"),
            "open_disputes": overview.get("open_disputes", 0),
        })
    return {"overview": overview}


@app.get("/api/admin/withdrawals")
async def api_admin_withdrawals(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"withdrawals": await wallet_service.admin_withdrawals()}


@app.get("/api/admin/deposit-reviews")
async def api_admin_deposit_reviews(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"reviews": await wallet_service.admin_deposit_reviews()}


@app.post("/api/admin/deposit-reviews/{review_id}/credit")
async def api_admin_credit_deposit_review(review_id: int, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "finance")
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
    admin_id = require_admin(tg_user, "finance")
    try:
        result = await wallet_service.approve_withdrawal(withdrawal_id, admin_id, payload.note)
        await write_admin_audit(admin_id, "withdrawal_approve", "withdrawal", str(withdrawal_id), payload.note)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@app.get("/api/admin/chain-payouts")
async def api_admin_chain_payouts(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"payouts": await db.list_chain_payouts_for_review()}


@app.post("/api/admin/chain-payouts/{deal_code}/reconcile")
async def api_admin_reconcile_chain_payout(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "finance")
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    if deal.get("status") != "paid" or deal.get("payment_source") != "chain" or deal.get("payout_state") not in ("sending", "nft_sent", "seller_paid", "fee_paid", "manual_review"):
        raise HTTPException(status_code=409, detail="Сделка не ожидает ручной сверки chain-выплаты")
    try:
        nft_receipt = await ton_service.verify_nft_transfer_received(
            deal["nft_address"], deal["buyer_wallet"],
            expected_previous_owner=ton_service.escrow_address,
        )
        seller_receipt = await ton_service.verify_ton_transfer_received(
            deal["seller_wallet"], Decimal(str(deal["price_ton"])),
            f"SnapDeal {deal['deal_code']} payout",
            expected_sender=ton_service.escrow_address,
        )
        fee_amount = Decimal(str(deal["fee_ton"]))
        if fee_amount > 0:
            if not settings.FEE_WALLET:
                raise HTTPException(status_code=503, detail="FEE_WALLET не настроен; сверка комиссии невозможна")
            fee_destination = normalize_ton_address(settings.FEE_WALLET)
            fee_receipt = await ton_service.verify_ton_transfer_received(
                fee_destination, fee_amount, f"SnapDeal {deal['deal_code']} fee",
                expected_sender=ton_service.escrow_address,
            )
        else:
            fee_receipt = "skipped"
        completed = await db.admin_complete_chain_payout_reconciliation(
            deal_code, nft_receipt, seller_receipt, fee_receipt, admin_id
        )
        if not completed:
            raise HTTPException(status_code=409, detail="Состояние сделки изменилось; повторите сверку")
        try:
            await notify_deal_users(
                completed, f"✅ Выплата по сделке {deal_code} подтверждена по on-chain receipts."
            )
        except Exception:
            logger.exception("Chain payout reconciled but participant notification failed for %s", deal_code)
        return {"status": "reconciled", "receipts": {
            "nft": nft_receipt, "seller": seller_receipt, "fee": fee_receipt
        }}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        logger.exception("Chain payout reconciliation failed for %s", deal_code)
        raise HTTPException(status_code=502, detail="Не удалось проверить полный комплект receipts в TON") from exc

@app.get("/api/admin/refunds")
@app.get("/api/admin/nft-refunds")
async def api_admin_refunds(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"refunds": await db.list_refunds_for_review(limit=200)}


@app.post("/api/admin/refunds/{deal_code}/reconcile")
async def api_admin_reconcile_nft_refund(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "finance")
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    if deal.get("status") != "refund_review":
        raise HTTPException(status_code=409, detail="Возврат не ожидает ручной сверки")
    try:
        receipt_hash = await ton_service.verify_nft_transfer_received(
            deal["nft_address"], deal["seller_wallet"],
            expected_previous_owner=ton_service.escrow_address,
        )
        updated = await db.admin_reconcile_nft_refund(deal_code, receipt_hash, admin_id)
        if not updated:
            raise HTTPException(status_code=409, detail="Состояние возврата изменилось; повторите сверку")
        try:
            await notify_deal_users(updated, f"↩️ Возврат NFT по сделке {deal_code} подтверждён в TON.")
        except Exception:
            logger.exception("NFT refund reconciled but participant notification failed for %s", deal_code)
        return {"status": "reconciled", "receipt_tx": receipt_hash}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        logger.exception("NFT refund reconciliation failed for %s", deal_code)
        raise HTTPException(status_code=502, detail="Не удалось проверить NFT receipt в TON") from exc


@app.get("/api/admin/disputes")
async def api_admin_disputes(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "disputes")
    return {"disputes": await wallet_service.admin_disputes()}


@app.post("/api/admin/withdrawals/{withdrawal_id}/reject")
async def api_admin_reject_withdrawal(withdrawal_id: int, payload: AdminNoteRequest, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "finance")
    try:
        await wallet_service.reject_withdrawal(withdrawal_id, admin_id, payload.note)
        await write_admin_audit(admin_id, "withdrawal_reject", "withdrawal", str(withdrawal_id), payload.note)
        return {"status": "rejected"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/withdrawals/{withdrawal_id}/paid")
async def api_admin_mark_withdrawal_paid(withdrawal_id: int, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "finance")
    withdrawal = await wallet_service.get_withdrawal_for_reconciliation(withdrawal_id)
    if not withdrawal:
        raise HTTPException(status_code=404, detail="Заявка на вывод не найдена")
    if withdrawal.get("status") not in ("approved", "manual_review"):
        raise HTTPException(status_code=409, detail="Вывод не ожидает ручной сверки")
    try:
        receipt_hash = await ton_service.verify_ton_transfer_received(
            withdrawal["destination_wallet"],
            Decimal(str(withdrawal["amount_ton"])),
            f"SnapDeal withdrawal #{withdrawal_id}",
            expected_sender=ton_service.escrow_address,
        )
        result = await wallet_service.mark_withdrawal_paid(
            withdrawal_id, admin_id, receipt_hash
        )
        if result.get("status") == "paid":
            await write_admin_audit(
                admin_id, "withdrawal_mark_paid", "withdrawal", str(withdrawal_id),
                "verified recipient receipt: " + receipt_hash,
            )
        return {**result, "receipt_tx": receipt_hash}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        logger.exception("Withdrawal reconciliation failed for %s", withdrawal_id)
        raise HTTPException(status_code=502, detail="Не удалось проверить TON receipt получателя") from exc



@app.get("/api/admin/payouts")
async def api_admin_wallet_payouts(tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "finance")
    return {"payouts": await db.admin_wallet_payouts()}


@app.post("/api/admin/payouts/{deal_code}/confirm-nft-sent")
async def api_admin_confirm_wallet_nft_sent(deal_code: str, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "finance")
    deal = await db.get_deal(deal_code)
    if not deal:
        raise HTTPException(status_code=404, detail="Сделка не найдена")
    if deal.get("status") != "paid" or deal.get("payment_source") != "wallet" or deal.get("payout_state") not in ("nft_sending", "manual_review"):
        raise HTTPException(status_code=409, detail="Сделка не ожидает сверки NFT-выплаты")
    try:
        receipt_hash = await ton_service.verify_nft_transfer_received(
            deal["nft_address"], deal["buyer_wallet"],
            expected_previous_owner=ton_service.escrow_address,
        )
        await db.admin_confirm_wallet_nft_sent(deal_code, receipt_hash, admin_id)
        await write_admin_audit(admin_id, "wallet_payout_reconcile", "deal", deal_code, "verified recipient receipt: " + receipt_hash)
        return {"status": "reconciled", "receipt_tx": receipt_hash, "note": "Получение NFT подтверждено on-chain; внутренний ledger завершит расчёт"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        logger.exception("Wallet payout on-chain reconciliation failed for %s", deal_code)
        raise HTTPException(status_code=502, detail="Не удалось проверить NFT receipt в TON") from exc


@app.get("/api/admin/disputes/{dispute_id}/messages")
async def api_admin_dispute_messages(dispute_id: int, tg_user: dict = Depends(get_current_tg_user)):
    require_admin(tg_user, "disputes")
    return {"messages": await wallet_service.list_admin_dispute_messages(dispute_id)}


@app.post("/api/admin/disputes/{dispute_id}/resolve")
async def api_admin_resolve_dispute(dispute_id: int, payload: AdminDisputeResolution, tg_user: dict = Depends(get_current_tg_user)):
    admin_id = require_admin(tg_user, "disputes")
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
