import hashlib
import hmac
import json
import time
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

from fastapi import HTTPException

from app.security import verify_telegram_init_data


class TelegramInitDataTests(unittest.TestCase):
    def _signed_init_data(self, user_payload, auth_date=None):
        token = "test-bot-token"
        values = {
            "auth_date": str(int(time.time()) if auth_date is None else auth_date),
            "user": json.dumps(user_payload, separators=(",", ":")),
        }
        check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        values["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return token, urlencode(values)

    def test_accepts_valid_signed_user_payload(self):
        token, init_data = self._signed_init_data({"id": 12345, "first_name": "Test"})
        with patch("app.security.settings.BOT_TOKEN", token):
            user = verify_telegram_init_data(init_data)
        self.assertEqual(user["id"], 12345)

    def test_rejects_duplicate_fields(self):
        with patch("app.security.settings.BOT_TOKEN", "test-bot-token"):
            with self.assertRaises(HTTPException):
                verify_telegram_init_data("auth_date=1&auth_date=2&hash=deadbeef")

    def test_rejects_non_object_user_payload(self):
        token, init_data = self._signed_init_data(["not", "a", "user"])
        with patch("app.security.settings.BOT_TOKEN", token):
            with self.assertRaises(HTTPException):
                verify_telegram_init_data(init_data)

    def test_rejects_expired_signed_init_data(self):
        token, init_data = self._signed_init_data(
            {"id": 12345}, auth_date=int(time.time()) - 86401
        )
        with patch("app.security.settings.BOT_TOKEN", token):
            with self.assertRaises(HTTPException) as raised:
                verify_telegram_init_data(init_data)
        self.assertEqual(raised.exception.status_code, 401)

    def test_rejects_future_dated_signed_init_data(self):
        token, init_data = self._signed_init_data(
            {"id": 12345}, auth_date=int(time.time()) + 31
        )
        with patch("app.security.settings.BOT_TOKEN", token):
            with self.assertRaises(HTTPException) as raised:
                verify_telegram_init_data(init_data)
        self.assertEqual(raised.exception.status_code, 401)

    def test_uses_configured_max_age(self):
        token, init_data = self._signed_init_data(
            {"id": 12345}, auth_date=int(time.time()) - 61
        )
        with (
            patch("app.security.settings.BOT_TOKEN", token),
            patch("app.security.settings.TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", 60),
        ):
            with self.assertRaises(HTTPException) as raised:
                verify_telegram_init_data(init_data)
        self.assertEqual(raised.exception.status_code, 401)

    def test_rejects_non_positive_configured_max_age(self):
        token, init_data = self._signed_init_data({"id": 12345})
        with (
            patch("app.security.settings.BOT_TOKEN", token),
            patch("app.security.settings.TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", 0),
        ):
            with self.assertRaises(HTTPException) as raised:
                verify_telegram_init_data(init_data)
        self.assertEqual(raised.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
