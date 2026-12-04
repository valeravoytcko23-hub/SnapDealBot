import hashlib, hmac, json, time
from urllib.parse import parse_qsl
from fastapi import HTTPException, Header
from app.config import settings
def verify_telegram_init_data(init_data: str) -> dict:
    if not settings.BOT_TOKEN: raise HTTPException(status_code=503, detail="Telegram authentication is not configured")
    if not init_data: raise HTTPException(status_code=401, detail="Missing Telegram initData")
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, keep_blank_values=True)
        parsed = dict(pairs)
        if len(parsed) != len(pairs):
            raise ValueError("duplicate initData field")
    except ValueError:
        raise HTTPException(status_code=401, detail="Malformed Telegram initData")
    received_hash = parsed.pop("hash", None)
    if not received_hash: raise HTTPException(status_code=401, detail="Missing hash in initData")
    check = "\n".join(f"{k}={v}" for k,v in sorted(parsed.items()))
    secret = hmac.new(b"WebAppData", settings.BOT_TOKEN.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash): raise HTTPException(status_code=401, detail="Invalid Telegram initData signature")
    try:
        auth_date = int(parsed.get("auth_date","0")); now = int(time.time())
        if auth_date <= 0 or auth_date > now + 60 or now-auth_date > 86400: raise HTTPException(status_code=401, detail="Telegram initData has expired")
        user = json.loads(parsed.get("user","{}"))
        if not isinstance(user,dict) or not user.get("id"): raise ValueError()
        return user
    except (ValueError,TypeError,json.JSONDecodeError): raise HTTPException(status_code=401, detail="Invalid Telegram user payload")
async def get_current_tg_user(x_telegram_init_data: str = Header(default="")) -> dict:
    return verify_telegram_init_data(x_telegram_init_data)
