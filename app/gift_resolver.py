"""Telegram Gift input parsing and provider readiness checks.

The resolver deliberately does not guess an on-chain address from a Telegram slug.
Getgems Gift API access is restricted and must be granted to the application first.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from tonutils.utils import Address

_TELEGRAM_GIFT_HOSTS = {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}
_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def parse_telegram_gift_link(value: str) -> str | None:
    """Return a gift slug for supported t.me/nft/<slug> links, else None."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in _TELEGRAM_GIFT_HOSTS:
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2 or parts[0].lower() != "nft" or not _SLUG_RE.fullmatch(parts[1]):
        return None
    return parts[1]


def is_ton_address(value: str) -> bool:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value.strip()):
        return False
    try:
        Address(value.strip())
        return True
    except Exception:
        return False


def classify_nft_input(value: str) -> tuple[str, str]:
    """Return ('telegram_gift', slug) or ('ton_address', normalized-address)."""
    slug = parse_telegram_gift_link(value)
    if slug:
        return "telegram_gift", slug
    if is_ton_address(value):
        return "ton_address", value.strip()
    raise ValueError("Вставьте ссылку t.me/nft/... или корректный TON-адрес")
