"""TON Connect proof v2 verification helpers."""
import base64
import hashlib
import struct
import time

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from tonutils.utils import Address

from app.ton_service import normalize_ton_address


def _raw_address(address: str) -> tuple[int, bytes]:
    canonical = Address(normalize_ton_address(address)).to_str(False)
    workchain_text, hash_text = canonical.split(":", 1)
    account_hash = bytes.fromhex(hash_text)
    if len(account_hash) != 32:
        raise ValueError("Invalid TON account hash")
    return int(workchain_text), account_hash


def ton_connect_message_hash(address: str, domain: str, timestamp: int, payload: str) -> bytes:
    workchain, account_hash = _raw_address(address)
    domain_bytes = domain.encode("utf-8")
    message = (
        b"ton-proof-item-v2/"
        + struct.pack("<i", workchain)
        + account_hash
        + struct.pack("<I", len(domain_bytes))
        + domain_bytes
        + struct.pack("<Q", timestamp)
        + payload.encode("utf-8")
    )
    message_hash = hashlib.sha256(message).digest()
    return hashlib.sha256(b"\xff\xffton-connect" + message_hash).digest()


def verify_ton_connect_proof(
    *,
    address: str,
    payload: str,
    timestamp: int,
    domain: dict,
    expected_domain: str,
    signature_b64: str,
    public_key_hex: str,
) -> None:
    if not isinstance(domain, dict):
        raise ValueError("Invalid TON Connect domain")
    domain_value = domain.get("value")
    domain_length = domain.get("lengthBytes")
    if domain_value != expected_domain or not isinstance(domain_length, int):
        raise ValueError("TON Connect domain mismatch")
    if domain_length != len(expected_domain.encode("utf-8")):
        raise ValueError("TON Connect domain length mismatch")
    now = int(time.time())
    if timestamp > now + 30 or now - timestamp > 300:
        raise ValueError("TON Connect proof timestamp is expired")
    if not payload or len(payload) > 256:
        raise ValueError("Invalid TON Connect payload")
    try:
        signature = base64.b64decode(signature_b64, validate=True)
        public_key = bytes.fromhex(public_key_hex)
        if len(signature) != 64 or len(public_key) != 32:
            raise ValueError("Invalid Ed25519 key or signature length")
        digest = ton_connect_message_hash(address, expected_domain, timestamp, payload)
        VerifyKey(public_key).verify(digest, signature)
    except (ValueError, BadSignatureError) as exc:
        raise ValueError("TON Connect signature verification failed") from exc
