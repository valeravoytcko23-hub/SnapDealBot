import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import Header, HTTPException

from app.config import settings


def verify_telegram_init_data(init_data: str) -> dict:
    if not init_data:
        raise HTTPException(status_code=401, detail="Missing Telegram initData")

    try:
        pairs = parse_qsl(init_data, strict_parsing=True)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Malformed Telegram initData") from exc
    parsed = dict(pairs)
    if len(parsed) != len(pairs):
        raise HTTPException(status_code=401, detail="Duplicate fields in Telegram initData")
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing hash in initData")
    if not settings.BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Telegram authentication is not configured")

    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(parsed.items()))
    secret_key = hmac.new(
        b"WebAppData", settings.BOT_TOKEN.encode("utf-8"), hashlib.sha256
    ).digest()
    calculated_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid Telegram initData signature")

    try:
        auth_date = int(parsed["auth_date"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid auth_date in initData") from exc

    now = int(time.time())
    max_age = settings.TELEGRAM_INIT_DATA_MAX_AGE_SECONDS
    if max_age <= 0:
        raise HTTPException(status_code=503, detail="Telegram initData max age is not configured")
    if auth_date > now + 30 or now - auth_date > max_age:
        raise HTTPException(status_code=401, detail="Telegram initData has expired")

    user_raw = parsed.get("user")
    if not user_raw:
        raise HTTPException(status_code=401, detail="No user payload in initData")

    try:
        user = json.loads(user_raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid user payload in initData") from exc
    if not isinstance(user, dict) or not str(user.get("id", "")).isdigit():
        raise HTTPException(status_code=401, detail="Invalid Telegram user payload")
    return user


async def get_current_tg_user(x_telegram_init_data: str = Header(default="")) -> dict:
    return verify_telegram_init_data(x_telegram_init_data)
