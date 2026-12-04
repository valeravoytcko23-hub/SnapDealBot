import logging
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, CommandObject
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from app.config import settings
from app.database import db
from app.wallet_service import wallet_service

logger = logging.getLogger("snapdeal.bot")

bot = Bot(token=settings.BOT_TOKEN) if settings.BOT_TOKEN else None
dp = Dispatcher()


def build_webapp_keyboard(deal_code: str | None = None) -> InlineKeyboardMarkup:
    url = settings.WEBAPP_URL.rstrip("/")
    if deal_code:
        url = f"{url}/?deal={deal_code}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Открыть SnapDeal" if not deal_code else f"Открыть сделку {deal_code}",
                    web_app=WebAppInfo(url=url),
                )
            ]
        ]
    )


@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    if message.from_user:
        await db.upsert_user(
            user_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
        )

    if command.args and command.args.startswith("ref_"):
        ref_value = command.args.replace("ref_", "", 1).strip()
        if ref_value.isdigit():
            try:
                await wallet_service.attach_referral(message.from_user.id, int(ref_value))
            except Exception as exc:
                logger.warning("Referral registration failed: %s", exc)

    deal_code = None
    if command.args and command.args.startswith("deal_"):
        deal_code = command.args.replace("deal_", "", 1).strip().upper()

    if deal_code:
        text = (
            f"🛡 <b>SnapDeal — Авто-гарант NFT в TON</b>\n\n"
            f"Вас пригласили в безопасную сделку <code>{deal_code}</code>.\n"
            f"Нажмите кнопку ниже, чтобы открыть карточку сделки, проверить NFT через ИИ и подключить кошелёк."
        )
    else:
        text = (
            "🛡 <b>SnapDeal — Автоматический NFT-гарант в сети TON</b>\n\n"
            "• Продавец отправляет NFT в сейф бота\n"
            "• Покупатель оплачивает в TON через TON Connect\n"
            "• Бот проверяет актив и автоматически рассылает NFT и деньги обоим\n"
            "• Встроенный ИИ проверяет коллекции на фейки и помогает в сделке\n"
            "• Внутренний TON-баланс, история и реферальные бонусы\n\n"
            "Нажмите кнопку ниже, чтобы открыть Mini App:"
        )

    await message.answer(text, parse_mode="HTML", reply_markup=build_webapp_keyboard(deal_code))


@dp.message(F.text)
async def fallback_message(message: Message) -> None:
    await message.answer(
        "Используйте Mini App <b>SnapDeal</b> для создания и проведения безопасных NFT-сделок:",
        parse_mode="HTML",
        reply_markup=build_webapp_keyboard(),
    )


async def notify_deal_users(deal: dict, text: str) -> None:
    if not bot:
        return
    recipients = {uid for uid in (deal.get("seller_id"), deal.get("buyer_id"), deal.get("creator_id")) if uid}
    kb = build_webapp_keyboard(deal["deal_code"])
    for uid in recipients:
        try:
            await bot.send_message(chat_id=uid, text=text, parse_mode="HTML", reply_markup=kb)
        except Exception as exc:
            logger.warning("Failed to send TG notification to %s: %s", uid, exc)
