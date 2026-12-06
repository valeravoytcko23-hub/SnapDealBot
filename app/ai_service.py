import json
import logging
import httpx
from app.config import settings

logger = logging.getLogger("snapdeal.ai")


class AIService:
    async def _chat_json(self, system_prompt: str, user_prompt: str) -> dict:
        if not settings.AI_API_KEY:
            return {}
        url = f"{settings.AI_BASE_URL.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {settings.AI_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": settings.AI_MODEL,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=25) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return json.loads(content)

    async def _chat_text(self, system_prompt: str, messages: list[dict]) -> str:
        if not settings.AI_API_KEY:
            return (
                "ИИ-ассистент работает в базовом режиме: проверьте адрес коллекции NFT "
                "и следуйте таймеру 20 минут на каждый этап сделки."
            )
        url = f"{settings.AI_BASE_URL.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {settings.AI_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": settings.AI_MODEL,
            "temperature": 0.35,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
        }
        async with httpx.AsyncClient(timeout=25) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("AI provider returned an empty response")
            return content.strip()

    async def analyze_nft_and_terms(self, nft_info: dict, price_ton: str, terms_note: str | None) -> dict:
        verified = bool(nft_info.get("verified"))
        has_collection = bool(nft_info.get("collection_address"))
        default_score = 88 if verified else (52 if has_collection else 25)
        default_level = "low" if verified else ("medium" if has_collection else "high")
        default_summary = (
            "Коллекция верифицирована в TON API. Признаков подделки не обнаружено."
            if verified
            else "Коллекция не имеет официальной верификации в TON API — обязательно сверьте адрес коллекции перед оплатой."
        )

        if not settings.AI_API_KEY:
            return {
                "risk_score": default_score,
                "risk_level": default_level,
                "summary": default_summary,
                "flags": [],
            }

        system_prompt = (
            "Ты — встроенный ИИ-аудитор безопасности NFT-сделок в сервисе SnapDeal (сеть TON). "
            "Оцени риски поддельной коллекции (клон), странных условий сделки и безопасности обмена. "
            "Ответь СТРОГО в JSON формате с ключами: "
            '{"risk_score": int (0..100, где 100 = максимально безопасно), '
            '"risk_level": "low" | "medium" | "high", '
            '"summary": "краткий вывод на русском до 220 символов", '
            '"flags": ["короткий пункт риска или плюса"]}.'
        )
        user_prompt = json.dumps(
            {
                "nft_name": nft_info.get("nft_name"),
                "collection_name": nft_info.get("collection_name"),
                "collection_address": nft_info.get("collection_address"),
                "verified": verified,
                "trust": nft_info.get("trust"),
                "on_sale_now": bool(nft_info.get("sale")),
                "price_ton": price_ton,
                "custom_terms": terms_note or "",
            },
            ensure_ascii=False,
        )
        try:
            res = await self._chat_json(system_prompt, user_prompt)
            if not isinstance(res, dict):
                raise ValueError("AI returned a non-object response")
            score_raw = res.get("risk_score", default_score)
            if isinstance(score_raw, bool):
                raise ValueError("AI risk_score must be an integer")
            score = int(score_raw)
            if not 0 <= score <= 100:
                raise ValueError("AI risk_score is outside 0..100")
            level = str(res.get("risk_level", default_level)).lower()
            if level not in {"low", "medium", "high"}:
                raise ValueError("AI risk_level is invalid")
            summary = str(res.get("summary", default_summary))[:220]
            flags_raw = res.get("flags", [])
            if not isinstance(flags_raw, list):
                raise ValueError("AI flags must be a list")
            flags = [str(flag)[:120] for flag in flags_raw[:10] if isinstance(flag, (str, int, float))]
            return {
                "risk_score": score,
                "risk_level": level,
                "summary": summary,
                "flags": flags,
            }
        except Exception as exc:
            logger.warning("AI NFT analysis fallback: %s", exc)
            return {
                "risk_score": default_score,
                "risk_level": default_level,
                "summary": default_summary,
                "flags": [],
            }

    async def deal_assistant_reply(self, deal: dict, history: list[dict], user_question: str) -> str:
        payout_automation = settings.WALLET_CUSTODY_ENABLED and settings.PAYOUT_AUTOMATION_ENABLED
        payout_policy = (
            "Автоматические выплаты включены только в специально настроенном worker; "
            "никогда не утверждай, что выплата завершена без подтверждённого статуса сделки."
            if payout_automation
            else "Автоматические выплаты отключены в текущем окружении; не обещай автоматическую передачу NFT или TON. "
                 "Ориентируй пользователя на отображаемый статус и официальную поддержку."
        )
        system_prompt = (
            "Ты — ИИ-помощник SnapDeal (TON NFT Escrow). Отвечай кратко, по делу и на русском языке. "
            f"Комиссия рассчитывается по настройке {settings.COMMISSION_PERCENT}% без минимальной комиссии; "
            "фактические суммы fee_ton и total_buyer_ton в данных сделки являются единственным источником истины. "
            f"Резерв газа: {settings.GAS_RESERVE_TON} TON. Таймер этапа: {settings.STEP_TIMEOUT_MINUTES} минут. "
            "NFT должен поступить на адрес эскроу и быть подтверждён сетью до оплаты покупателем. "
            "Не проси пользователя отправлять средства напрямую контрагенту. "
            + payout_policy + " ИИ не является арбитром, не меняет статус сделки и не подтверждает транзакции. "
            f"Данные сделки: код={deal['deal_code']}, статус={deal['status']}, "
            f"NFT={deal['nft_name']} (verified={deal['nft_verified']}), "
            f"цена={deal['price_ton']} TON, комиссия={deal['fee_ton']} TON, "
            f"к оплате покупателем={deal['total_buyer_ton']} TON, "
            f"риск-скор ИИ={deal.get('ai_risk_score')}/100 ({deal.get('ai_summary')})."
        )
        messages = []
        for msg in history[-10:]:
            role = "assistant" if msg["sender_role"] == "ai" else "user"
            messages.append({"role": role, "content": f"[{msg['sender_role']}]: {msg['message']}"})
        if not messages or not messages[-1]["content"].endswith(user_question):
            messages.append({"role": "user", "content": user_question})
        try:
            return await self._chat_text(system_prompt, messages)
        except Exception as exc:
            logger.warning("AI deal assistant fallback: %s", exc)
            return (
                "Сейчас внешний ИИ временно недоступен. Подтверждённый статус сделки: "
                + str(deal["status"])
                + ". Не отправляйте дополнительные средства и не подтверждайте перевод по сообщениям — "
                "ориентируйтесь на статус в SnapDeal."
            )


ai_service = AIService()
