"""Read-only TON Testnet API smoke test using the public address in TON docs.

No project addresses, credentials, wallets, signers, or database are needed.
This performs one GET request and validates the live low-level transaction shape.
"""
from __future__ import annotations

import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE_URL = "https://testnet.tonapi.io"
# Public Testnet address and sample transaction documented by TON's own guide.
SAMPLE_ADDRESS = "0QD-SuoCHsCL2pIZfE8IAKsjc0aDpDUQAoo-ALHl2mje04A-"


def fetch_transactions() -> dict:
    url = f"{BASE_URL}/v2/blockchain/accounts/{SAMPLE_ADDRESS}/transactions?limit=5"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "SnapDeal-Testnet-ReadOnly-Smoke/1.0"})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                if response.status != 200:
                    raise RuntimeError(f"TONAPI returned HTTP {response.status}")
                payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    raise RuntimeError("TONAPI response is not a JSON object")
                return payload
        except HTTPError as exc:
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504}:
                raise RuntimeError(f"TONAPI returned HTTP {exc.code}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(4 * (attempt + 1))
    raise RuntimeError(f"TONAPI Testnet request failed after retries: {type(last_error).__name__}")


def main() -> int:
    payload = fetch_transactions()
    transactions = payload.get("transactions")
    if not isinstance(transactions, list) or not transactions:
        raise RuntimeError("TONAPI returned no transactions for the documented public Testnet sample")

    required = {"hash", "lt", "in_msg", "out_msgs", "success", "aborted", "raw"}
    observed_types: set[str] = set()
    for index, transaction in enumerate(transactions):
        if not isinstance(transaction, dict):
            raise RuntimeError(f"Transaction {index} is not an object")
        missing = sorted(required - transaction.keys())
        if missing:
            raise RuntimeError(f"Transaction {index} misses low-level fields: {', '.join(missing)}")
        tx_type = transaction.get("type") or transaction.get("transaction_type")
        if not isinstance(tx_type, str) or not tx_type:
            raise RuntimeError(f"Transaction {index} has no recognized TON transaction type")
        if not isinstance(transaction["in_msg"], dict):
            raise RuntimeError(f"Transaction {index} in_msg is not an object")
        if not isinstance(transaction["out_msgs"], list):
            raise RuntimeError(f"Transaction {index} out_msgs is not an array")
        if not isinstance(transaction["success"], bool) or not isinstance(transaction["aborted"], bool):
            raise RuntimeError(f"Transaction {index} success/aborted flags are not booleans")
        observed_types.add(tx_type)

    print("TON TESTNET PUBLIC READ-ONLY SMOKE: PASS")
    print(f"[OK] Official Testnet TONAPI endpoint: {BASE_URL}")
    print(f"[OK] Public sample account returned {len(transactions)} transaction(s)")
    print(f"[OK] Low-level transaction envelope includes: {', '.join(sorted(required))}")
    print(f"[OK] Transaction type field(s): {', '.join(sorted(observed_types))}")
    print("One HTTP GET only. No credentials, wallet keys, transfers, or database access.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
