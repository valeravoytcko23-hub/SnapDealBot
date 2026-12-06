import asyncio
import logging
from decimal import Decimal
import httpx
from tonutils.client import TonapiClient
from tonutils.wallet import WalletV4R2
from tonutils.utils import Address
from app.config import settings

logger = logging.getLogger("snapdeal.ton")

NANO = Decimal("1000000000")


def normalize_ton_hash(value: object) -> str:
    """Normalize hexadecimal TON hashes only; Base64 hashes are case-sensitive."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    hex_candidate = text[2:] if text.startswith("0x") else text
    if len(hex_candidate) == 64:
        try:
            bytes.fromhex(hex_candidate)
        except ValueError:
            pass
        else:
            return hex_candidate.lower()
    return text


def normalize_ton_address(raw_input: str) -> str:
    if not isinstance(raw_input, str):
        raise ValueError("Некорректный TON-адрес")
    text = raw_input.strip()
    if not text or any(ch.isspace() for ch in text):
        raise ValueError("Некорректный TON-адрес")
    try:
        addr = Address(text)
        return addr.to_str(is_user_friendly=True, is_bounceable=True)
    except Exception as exc:
        raise ValueError("Некорректный TON-адрес") from exc


def addresses_equal(addr1: str | None, addr2: str | None) -> bool:
    if not addr1 or not addr2:
        return False
    try:
        return Address(addr1).to_str(False) == Address(addr2).to_str(False)
    except Exception:
        return False


def _ordinary_transaction_succeeded(transaction: dict) -> bool:
    """Accept the documented TonAPI 'type' field and legacy fixture alias."""
    return (
        transaction.get("success") is True
        and transaction.get("aborted") is False
        and transaction.get("type", transaction.get("transaction_type")) == "TransOrd"
        and transaction.get("raw") is not None
    )


def _internal_unbounced_message(message: dict) -> bool:
    # TonAPI's low-level Message carries source/destination and bounce status.
    # Older fixtures additionally expose msg_type; when present it must agree.
    if message.get("bounced") is not False:
        return False
    if "msg_type" in message and message.get("msg_type") != "int_msg":
        return False
    return bool(message.get("source"))


def _plain_text_comment(message: dict) -> str | None:
    """Read only explicitly decoded text; never interpret arbitrary raw BOCs."""
    body = message.get("decoded_body")
    if isinstance(body, dict) and isinstance(body.get("text"), str):
        value = body["text"].strip()
        return value or None

    decoded = message.get("message")
    if isinstance(decoded, str) and not message.get("message_decode_error"):
        value = decoded.strip()
        if value:
            return value

    data = message.get("msg_data")
    if isinstance(data, dict) and data.get("@type") in {"msg.dataText", "msg.dataDecryptedText"}:
        encoded = data.get("text")
        if isinstance(encoded, str):
            import base64
            try:
                value = base64.b64decode(encoded, validate=True).decode("utf-8").strip()
            except (ValueError, UnicodeDecodeError):
                return None
            return value or None
    return None


def _is_zero_opcode(message: dict) -> bool:
    opcode = message.get("op_code", message.get("opcode"))
    if opcode is None:
        data = message.get("msg_data")
        return isinstance(data, dict) and data.get("@type") == "msg.dataText"
    return str(opcode).lower() in {"0x00000000", "0", "00000000"}


def extract_native_ton_transfer_candidate(transaction: dict, escrow_address: str) -> dict | None:
    """Strictly extract a plain TON transfer from a TonAPI account transaction.

    This is a candidate decoder, not a payment-credit decision: callers must
    still match the deal/deposit intent, expected sender, amount and business
    state in the database. Unknown or partially decoded messages fail closed.
    """
    if not isinstance(transaction, dict) or not _ordinary_transaction_succeeded(transaction):
        return None

    message = transaction.get("in_msg")
    if not isinstance(message, dict) or not _internal_unbounced_message(message):
        return None
    if not addresses_equal(message.get("destination"), escrow_address):
        return None
    if not _is_zero_opcode(message):
        return None

    comment = _plain_text_comment(message)
    if not comment:
        return None

    try:
        amount_nano = Decimal(str(message.get("value")))
        tx_lt = int(transaction["lt"])
        tx_hash = normalize_ton_hash(transaction["hash"])
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None
    if not amount_nano.is_finite() or amount_nano <= 0 or tx_lt <= 0 or not tx_hash:
        return None

    compute = transaction.get("compute_phase")
    if isinstance(compute, dict) and compute.get("success") is not True:
        return None
    action = transaction.get("action_phase")
    if isinstance(action, dict) and action.get("success") is not True:
        return None

    return {
        "kind": "native_ton_transfer",
        "transaction_hash": tx_hash,
        "lt": tx_lt,
        "sender": message["source"],
        "recipient": message["destination"],
        "amount_nano": amount_nano,
        "comment": comment,
    }


def extract_nft_ownership_notification_candidate(
    transaction: dict, escrow_address: str
) -> dict | None:
    """Recognize a TEP-62 ownership_assigned notification for manual review only."""
    if not isinstance(transaction, dict):
        return None
    if not _ordinary_transaction_succeeded(transaction):
        return None
    message = transaction.get("in_msg")
    if not isinstance(message, dict) or not _internal_unbounced_message(message):
        return None
    if not addresses_equal(message.get("destination"), escrow_address):
        return None
    # TEP-62 ownership_assigned opcode. The NFT item contract is the message sender.
    if str(message.get("op_code") or "").lower() not in {"0x05138d91", "85138d91"}:
        return None
    nft_item = message.get("source")
    body = message.get("decoded_body")
    if not nft_item or not isinstance(body, dict):
        return None
    previous_owner = body.get("prev_owner") or body.get("previous_owner")
    if not isinstance(previous_owner, str) or not previous_owner:
        return None
    try:
        tx_lt = int(transaction["lt"])
        tx_hash = normalize_ton_hash(transaction["hash"])
    except (KeyError, ValueError, TypeError):
        return None
    if tx_lt <= 0 or not tx_hash:
        return None
    compute = transaction.get("compute_phase")
    if isinstance(compute, dict) and compute.get("success") is not True:
        return None
    action = transaction.get("action_phase")
    if isinstance(action, dict) and action.get("success") is not True:
        return None
    return {
        "kind": "nft_ownership_assigned",
        "transaction_hash": tx_hash,
        "lt": tx_lt,
        "nft_item_address": nft_item,
        "previous_owner": previous_owner,
        "recipient": message["destination"],
    }


def extract_escrow_transaction_candidate(
    transaction: dict, escrow_address: str
) -> dict | None:
    """Try supported low-level message decoders; unknown messages stay unclassified."""
    return (
        extract_native_ton_transfer_candidate(transaction, escrow_address)
        or extract_nft_ownership_notification_candidate(transaction, escrow_address)
    )


def validate_finalized_trace(trace: dict) -> tuple[bool, str]:
    """Apply TonAPI's structural trace-finalization rule, then require tx success."""
    if not isinstance(trace, dict) or trace.get("emulated") is not False:
        return False, "missing_or_emulated_trace"

    def visit(node: dict) -> str | None:
        if not isinstance(node, dict) or node.get("emulated") is not False:
            return "trace_structure_incomplete"
        tx = node.get("transaction")
        if not isinstance(tx, dict):
            return "trace_structure_incomplete"
        if tx.get("success") is not True or tx.get("aborted") is not False:
            return "trace_contains_failed_or_incomplete_transaction"

        out_msgs = tx.get("out_msgs")
        if not isinstance(out_msgs, list):
            return "trace_structure_incomplete"
        children = node.get("children")
        if not isinstance(children, list):
            return "trace_structure_incomplete"

        # Internal messages are normal in TON multi-account operations. Treat
        # them as resolved only when a child transaction contains the same
        # inbound message hash; a bounced or unmatched message is not settled.
        child_inbound_hashes = set()
        for child in children:
            child_tx = child.get("transaction") if isinstance(child, dict) else None
            child_in = child_tx.get("in_msg") if isinstance(child_tx, dict) else None
            if isinstance(child_in, dict):
                msg_hash = child_in.get("hash") or child_in.get("hash_norm")
                if msg_hash:
                    child_inbound_hashes.add(normalize_ton_hash(msg_hash))

        for message in out_msgs:
            if not isinstance(message, dict) or not isinstance(message.get("msg_type"), str):
                return "trace_structure_incomplete"
            if message["msg_type"] == "int_msg":
                if message.get("bounced") is True:
                    return "trace_contains_bounced_internal_message"
                msg_hash = message.get("hash") or message.get("hash_norm")
                if not msg_hash or normalize_ton_hash(msg_hash) not in child_inbound_hashes:
                    return "trace_has_pending_internal_messages"

        for child in children:
            reason = visit(child)
            if reason:
                return reason
        return None

    reason = visit(trace)
    if reason:
        return False, reason
    return True, "finalized"


class TonService:
    def __init__(self) -> None:
        self._client: TonapiClient | None = None
        self._wallet: WalletV4R2 | None = None
        self._escrow_address: str = ""

    def init_client(self) -> None:
        """Initialize read-only TON API access without loading signing material."""
        if not settings.TONAPI_KEY:
            logger.warning("TONAPI_KEY is empty — blockchain queries will fail until configured")
        is_testnet = settings.TON_NETWORK.lower() == "testnet"
        self._client = TonapiClient(api_key=settings.TONAPI_KEY, is_testnet=is_testnet)

    def init_wallet(self) -> str:
        """Initialize the signing wallet; call only from an isolated worker runtime."""
        self.init_client()
        if settings.ESCROW_MNEMONIC:
            words = settings.ESCROW_MNEMONIC.strip().split()
            wallet, _, _, _ = WalletV4R2.from_mnemonic(self._client, words)
            self._wallet = wallet
            derived_address = wallet.address.to_str(is_user_friendly=True, is_bounceable=False)
            if settings.ESCROW_ADDRESS and not addresses_equal(settings.ESCROW_ADDRESS, derived_address):
                self._wallet = None
                raise RuntimeError("ESCROW_ADDRESS does not match ESCROW_MNEMONIC-derived wallet")
            self._escrow_address = derived_address
            logger.info("Escrow wallet initialized: %s", self._escrow_address)
        else:
            logger.warning("ESCROW_MNEMONIC is empty — payouts disabled until configured")
        return self._escrow_address

    @property
    def escrow_address(self) -> str:
        # The API process may read the public address but must never derive or
        # instantiate the signing wallet from ESCROW_MNEMONIC.
        return self._escrow_address or settings.ESCROW_ADDRESS

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if settings.TONAPI_KEY:
            headers["Authorization"] = f"Bearer {settings.TONAPI_KEY}"
        return headers

    async def get_wallet_public_key(self, wallet_input: str) -> str:
        """Read the on-chain wallet public key used by TON Connect proof verification."""
        wallet_address = normalize_ton_address(wallet_input)
        url = f"{settings.tonapi_base_url}/v2/accounts/{wallet_address}"
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(url, headers=self._headers())
            response.raise_for_status()
            data = response.json()
        public_key = str(data.get("public_key") or "").lower()
        if len(public_key) != 64:
            raise ValueError("TON account public key is unavailable")
        try:
            bytes.fromhex(public_key)
        except ValueError as exc:
            raise ValueError("TON account public key is malformed") from exc
        return public_key

    async def get_nft_info(self, nft_input: str) -> dict:
        nft_address = normalize_ton_address(nft_input)
        url = f"{settings.tonapi_base_url}/v2/nfts/{nft_address}"
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(url, headers=self._headers())
            if resp.status_code == 404:
                raise ValueError("NFT не найден в сети TON")
            resp.raise_for_status()
            data = resp.json()

        metadata = data.get("metadata") or {}
        collection = data.get("collection") or {}
        owner = data.get("owner") or {}
        previews = data.get("previews") or []

        image_url = ""
        if previews:
            image_url = previews[-1].get("url", "")
        if not image_url:
            image_url = metadata.get("image", "")

        collection_addr = collection.get("address")
        if collection_addr:
            try:
                collection_addr = Address(collection_addr).to_str(is_user_friendly=True, is_bounceable=True)
            except Exception:
                pass

        owner_addr = owner.get("address")
        if owner_addr:
            try:
                owner_addr = Address(owner_addr).to_str(is_user_friendly=True, is_bounceable=False)
            except Exception:
                pass

        trust = str(data.get("trust") or "").lower()
        verified = bool(data.get("verified")) or trust == "whitelist"

        return {
            "nft_address": nft_address,
            "nft_name": metadata.get("name") or f"NFT {nft_address[:6]}...{nft_address[-4:]}",
            "description": metadata.get("description") or "",
            "image": image_url,
            "collection_address": collection_addr,
            "collection_name": collection.get("name") or "Без коллекции",
            "owner_address": owner_addr,
            "verified": verified,
            "trust": trust or "unknown",
            "sale": data.get("sale"),
        }

    async def fetch_escrow_events(
        self, limit: int = 100, after_lt: int | None = None
    ) -> list[dict]:
        """Fetch account events using TONAPI's logical-time pagination.

        The caller persists the last fully processed event LT. A first run starts
        with the newest page; subsequent runs fetch strictly newer events in
        ascending order. High-level actions remain a transitional decoder only.
        """
        if not self.escrow_address or not settings.TONAPI_KEY:
            return []
        url = f"{settings.tonapi_base_url}/v2/accounts/{self.escrow_address}/events"
        params = {"limit": min(max(int(limit), 1), 100)}
        if after_lt is None:
            params["sort_order"] = "desc"
        else:
            params["after_lt"] = int(after_lt)
            params["sort_order"] = "asc"
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("events"), list):
                raise RuntimeError("Unexpected TONAPI account-events response")
            return data["events"]

    async def fetch_trace(self, transaction_hash: str) -> dict:
        """Fetch the low-level transaction trace containing this transaction."""
        if not transaction_hash:
            raise ValueError("transaction hash is required")
        url = f"{settings.tonapi_base_url}/v2/traces/{transaction_hash}"
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(url, headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("transaction"), dict):
            raise RuntimeError("Unexpected TONAPI trace response")
        return payload

    async def fetch_escrow_transactions(
        self, limit: int = 100, after_lt: int | None = None
    ) -> list[dict]:
        """Fetch low-level account transactions (including raw transaction BOC).

        TONAPI documents this blockchain endpoint separately from its
        high-level events/actions API. Results are ordered by logical time.
        """
        if not self.escrow_address or not settings.TONAPI_KEY:
            return []
        url = (
            f"{settings.tonapi_base_url}/v2/blockchain/accounts/"
            f"{self.escrow_address}/transactions"
        )
        params = {"limit": min(max(int(limit), 1), 1000)}
        if after_lt is None:
            params["sort_order"] = "desc"
        else:
            params["after_lt"] = int(after_lt)
            params["sort_order"] = "asc"
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(url, params=params, headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        transactions = payload.get("transactions") if isinstance(payload, dict) else None
        if not isinstance(transactions, list):
            raise RuntimeError("Unexpected TONAPI blockchain-transactions response")
        for transaction in transactions:
            if not isinstance(transaction, dict) or transaction.get("lt") is None or not transaction.get("hash"):
                raise RuntimeError("TONAPI returned a transaction without LT/hash")
        return transactions

    async def fetch_account_transactions(self, account: str, limit: int = 50) -> list[dict]:
        """Fetch recent low-level transactions for an arbitrary account."""
        address = normalize_ton_address(account)
        url = f"{settings.tonapi_base_url}/v2/blockchain/accounts/{address}/transactions"
        params = {"limit": min(max(int(limit), 1), 100)}
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(url, params=params, headers=self._headers())
            response.raise_for_status()
            payload = response.json()
        transactions = payload.get("transactions") if isinstance(payload, dict) else None
        if not isinstance(transactions, list):
            raise RuntimeError("Unexpected TONAPI account-transactions response")
        return transactions

    async def verify_ton_transfer_received(
        self,
        destination_wallet: str,
        amount_ton: Decimal,
        comment: str,
        *,
        expected_sender: str | None = None,
        attempts: int = 8,
        poll_seconds: float = 3,
    ) -> str:
        """Wait for an exact, successful inbound TON transfer and its resolved trace."""
        destination = normalize_ton_address(destination_wallet)
        expected_nano = Decimal(str(amount_ton)) * NANO
        if not expected_nano.is_finite() or expected_nano <= 0:
            raise ValueError("TON payout amount must be positive and finite")
        total_attempts = max(1, min(int(attempts), 20))
        for attempt in range(total_attempts):
            transactions = await self.fetch_account_transactions(destination, limit=50)
            for transaction in transactions:
                candidate = extract_native_ton_transfer_candidate(transaction, destination)
                if not candidate:
                    continue
                if expected_sender and not addresses_equal(candidate.get("sender"), expected_sender):
                    continue
                if candidate.get("comment") != comment:
                    continue
                if Decimal(str(candidate.get("amount_nano"))) != expected_nano:
                    continue
                trace = await self.fetch_trace(candidate["transaction_hash"])
                finalized, reason = validate_finalized_trace(trace)
                if finalized:
                    return candidate["transaction_hash"]
                logger.info(
                    "TON transfer candidate %s is not fully resolved yet: %s",
                    candidate["transaction_hash"], reason,
                )
            if attempt + 1 < total_attempts:
                await asyncio.sleep(max(0.25, min(float(poll_seconds), 10)))
        raise RuntimeError(
            f"TON transfer to {destination} was not confirmed with exact amount/comment and resolved trace"
        )

    async def verify_nft_transfer_received(
        self,
        nft_address: str,
        destination_wallet: str,
        *,
        expected_previous_owner: str,
        attempts: int = 8,
        poll_seconds: float = 3,
    ) -> str:
        """Require a finalized TEP-62 ownership notification and the resulting current owner."""
        nft = normalize_ton_address(nft_address)
        destination = normalize_ton_address(destination_wallet)
        previous_owner = normalize_ton_address(expected_previous_owner)
        total_attempts = max(1, min(int(attempts), 20))
        for attempt in range(total_attempts):
            transactions = await self.fetch_account_transactions(destination, limit=100)
            for transaction in transactions:
                candidate = extract_nft_ownership_notification_candidate(transaction, destination)
                if not candidate:
                    continue
                try:
                    candidate_nft = normalize_ton_address(str(candidate.get("nft_item_address") or ""))
                    candidate_previous = normalize_ton_address(str(candidate.get("previous_owner") or ""))
                    candidate_recipient = normalize_ton_address(str(candidate.get("recipient") or ""))
                except ValueError:
                    continue
                if not addresses_equal(candidate_nft, nft):
                    continue
                if not addresses_equal(candidate_previous, previous_owner):
                    continue
                if not addresses_equal(candidate_recipient, destination):
                    continue
                receipt_hash = normalize_ton_hash(candidate.get("transaction_hash"))
                if not receipt_hash:
                    continue
                trace = await self.fetch_trace(receipt_hash)
                finalized, reason = validate_finalized_trace(trace)
                if not finalized:
                    logger.info("NFT receipt %s is not finalized: %s", receipt_hash, reason)
                    continue
                info = await self.get_nft_info(nft)
                if not addresses_equal(info.get("owner_address"), destination):
                    continue
                return receipt_hash
            if attempt + 1 < total_attempts:
                await asyncio.sleep(max(0.25, min(float(poll_seconds), 10)))
        raise RuntimeError(
            f"NFT transfer to {destination} lacks a finalized ownership notification "
            f"from {previous_owner} for item {nft}"
        )

    async def is_nft_owned_by_escrow(self, nft_address: str) -> bool:
        try:
            info = await self.get_nft_info(nft_address)
            return addresses_equal(info.get("owner_address"), self.escrow_address)
        except Exception as exc:
            logger.error("Failed checking NFT ownership %s: %s", nft_address, exc)
            return False

    async def transfer_nft(self, nft_address: str, destination_wallet: str) -> str:
        if not self._wallet:
            raise RuntimeError("Escrow wallet is not initialized")
        tx_hash = await self._wallet.transfer_nft(
            destination=destination_wallet,
            nft_address=nft_address,
            amount=0.05,
        )
        return str(tx_hash)

    async def transfer_ton(self, destination_wallet: str, amount_ton: Decimal, comment: str = "") -> str:
        if not self._wallet:
            raise RuntimeError("Escrow wallet is not initialized")
        tx_hash = await self._wallet.transfer(
            destination=destination_wallet,
            amount=float(amount_ton),
            body=comment,
        )
        return str(tx_hash)

    async def execute_atomic_payout(self, deal: dict, on_step=None, on_receipt=None) -> tuple[str, str, str]:
        """Send sequential payouts and persist each returned transaction hash before continuing."""
        fee_amount = Decimal(str(deal["fee_ton"]))
        fee_destination = ""
        if fee_amount > 0:
            if not settings.FEE_WALLET:
                raise RuntimeError("FEE_WALLET is not configured; refusing to complete a fee-bearing payout")
            fee_destination = normalize_ton_address(settings.FEE_WALLET)

        nft_tx = await self.transfer_nft(
            nft_address=deal["nft_address"],
            destination_wallet=deal["buyer_wallet"],
        )
        if on_step:
            await on_step("nft", nft_tx)
        nft_receipt = await self.verify_nft_transfer_received(
            deal["nft_address"],
            deal["buyer_wallet"],
            expected_previous_owner=self.escrow_address,
        )
        if on_receipt:
            await on_receipt("nft", nft_receipt)

        seller_amount = Decimal(str(deal["price_ton"]))
        ton_tx = await self.transfer_ton(
            destination_wallet=deal["seller_wallet"],
            amount_ton=seller_amount,
            comment=f"SnapDeal {deal['deal_code']} payout",
        )
        if on_step:
            await on_step("seller", ton_tx)
        seller_receipt = await self.verify_ton_transfer_received(
            deal["seller_wallet"],
            seller_amount,
            f"SnapDeal {deal['deal_code']} payout",
            expected_sender=self.escrow_address,
        )
        if on_receipt:
            await on_receipt("seller", seller_receipt)

        fee_tx = "skipped"
        if fee_amount > 0:
            fee_tx = await self.transfer_ton(
                destination_wallet=fee_destination,
                amount_ton=fee_amount,
                comment=f"SnapDeal {deal['deal_code']} fee",
            )
        if on_step:
            await on_step("fee", fee_tx)
        if fee_amount > 0:
            fee_receipt = await self.verify_ton_transfer_received(
                fee_destination,
                fee_amount,
                f"SnapDeal {deal['deal_code']} fee",
                expected_sender=self.escrow_address,
            )
            if on_receipt:
                await on_receipt("fee", fee_receipt)
        elif on_receipt:
            await on_receipt("fee", "skipped")

        return nft_tx, ton_tx, fee_tx


ton_service = TonService()
