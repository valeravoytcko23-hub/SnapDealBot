import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException

from app.config import settings
from app.security import verify_telegram_init_data


def signed_init_data(token: str, auth_date: int) -> str:
    fields = {
        "auth_date": str(auth_date),
        "user": json.dumps({"id": 12345, "first_name": "Test"}, separators=(",", ":")),
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_valid_telegram_init_data(monkeypatch):
    monkeypatch.setattr(settings, "BOT_TOKEN", "test-token")
    payload = signed_init_data("test-token", int(time.time()))
    assert verify_telegram_init_data(payload)["id"] == 12345


def test_rejects_duplicate_fields(monkeypatch):
    monkeypatch.setattr(settings, "BOT_TOKEN", "test-token")
    with pytest.raises(HTTPException) as exc:
        verify_telegram_init_data("auth_date=1&auth_date=2&hash=abc")
    assert exc.value.status_code == 401


def test_rejects_expired_init_data(monkeypatch):
    monkeypatch.setattr(settings, "BOT_TOKEN", "test-token")
    payload = signed_init_data("test-token", int(time.time()) - 90000)
    with pytest.raises(HTTPException) as exc:
        verify_telegram_init_data(payload)
    assert exc.value.status_code == 401
