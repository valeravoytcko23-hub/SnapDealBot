"""Read-only preflight for an isolated TON Testnet rehearsal.

This command performs HTTP GETs and PostgreSQL SELECTs only. It never loads a
wallet signer, broadcasts transactions, changes database rows, or prints secrets.
Run it in the API/read-only environment, not in the signing worker.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

import asyncpg
import httpx

from app.config import settings
from app.ton_service import addresses_equal, normalize_ton_address


REQUIRED_TABLES = {
    "deals",
    "users",
    "ton_transaction_inbox",
    "ton_transaction_checkpoints",
    "admin_audit_log",
    "wallet_withdrawals",
}


def validate_read_only_config(config: Any) -> dict[str, str]:
    """Validate safe, read-only Testnet configuration without exposing values."""
    errors: list[str] = []
    if str(config.TON_NETWORK).strip().lower() != "testnet":
        errors.append("TON_NETWORK must be testnet")
    if config.tonapi_base_url != "https://testnet.tonapi.io":
        errors.append("TONAPI base URL is not the official Testnet endpoint")
    if not str(config.TONAPI_KEY).strip():
        errors.append("TONAPI_KEY is missing")
    if not str(config.DATABASE_URL).strip():
        errors.append("DATABASE_URL is missing")
    if str(config.ESCROW_MNEMONIC).strip():
        errors.append("ESCROW_MNEMONIC must not be present in the API/read-only environment")
    if bool(config.WALLET_CUSTODY_ENABLED) or bool(config.PAYOUT_AUTOMATION_ENABLED):
        errors.append("wallet custody and payout automation must both remain disabled")
    if bool(config.TON_HIGH_LEVEL_EVENTS_ENABLED):
        errors.append("TON_HIGH_LEVEL_EVENTS_ENABLED must remain false during preflight")

    addresses: dict[str, str] = {}
    for name in ("ESCROW_ADDRESS", "FEE_WALLET"):
        raw = str(getattr(config, name, "") or "").strip()
        if not raw:
            errors.append(f"{name} is missing")
            continue
        try:
            addresses[name] = normalize_ton_address(raw)
        except (TypeError, ValueError):
            errors.append(f"{name} is not a valid TON address")

    if len(addresses) == 2 and addresses_equal(
        addresses["ESCROW_ADDRESS"], addresses["FEE_WALLET"]
    ):
        errors.append("ESCROW_ADDRESS and FEE_WALLET must be different wallets")

    if errors:
        raise ValueError("; ".join(errors))
    return addresses


def _masked(address: str) -> str:
    return address[-8:]


async def _check_account(client: httpx.AsyncClient, base_url: str, address: str) -> None:
    response = await client.get(f"{base_url}/v2/accounts/{address}")
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not payload.get("address"):
        raise RuntimeError("TONAPI returned an unexpected account response")


async def _check_nft_owner(
    client: httpx.AsyncClient, base_url: str, nft_address: str, seller_address: str
) -> None:
    response = await client.get(f"{base_url}/v2/nfts/{nft_address}")
    response.raise_for_status()
    payload = response.json()
    owner = (payload.get("owner") or {}).get("address") if isinstance(payload, dict) else None
    if not owner or not addresses_equal(normalize_ton_address(owner), seller_address):
        raise RuntimeError("The selected Testnet NFT is not currently owned by the supplied seller wallet")


async def _check_database(database_url: str) -> None:
    connection = await asyncpg.connect(dsn=database_url, timeout=10, command_timeout=10)
    try:
        rows = await connection.fetch(
            """SELECT table_name FROM information_schema.tables
               WHERE table_schema='public' AND table_type='BASE TABLE'"""
        )
        present = {row["table_name"] for row in rows}
        missing = sorted(REQUIRED_TABLES - present)
        if missing:
            raise RuntimeError("Database schema is missing required tables: " + ", ".join(missing))
        await connection.fetchval("SELECT 1")
    finally:
        await connection.close()


async def run_preflight(
    config: Any,
    *,
    seller_wallet: str | None = None,
    buyer_wallet: str | None = None,
    nft_address: str | None = None,
) -> list[str]:
    addresses = validate_read_only_config(config)
    if nft_address and not seller_wallet:
        raise ValueError("--nft-address requires --seller-wallet")

    for label, raw in (("seller", seller_wallet), ("buyer", buyer_wallet), ("nft", nft_address)):
        if raw:
            try:
                addresses[label] = normalize_ton_address(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{label} address is invalid") from exc

    wallet_names = ("ESCROW_ADDRESS", "FEE_WALLET", "seller", "buyer")
    configured_wallets = [(name, addresses[name]) for name in wallet_names if name in addresses]
    for index, (left_name, left_address) in enumerate(configured_wallets):
        for right_name, right_address in configured_wallets[index + 1:]:
            if addresses_equal(left_address, right_address):
                raise ValueError(f"{left_name} and {right_name} must be different wallets")

    headers = {"Accept": "application/json", "Authorization": f"Bearer {config.TONAPI_KEY}"}
    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        await _check_account(client, config.tonapi_base_url, addresses["ESCROW_ADDRESS"])
        await _check_account(client, config.tonapi_base_url, addresses["FEE_WALLET"])
        for name in ("seller", "buyer"):
            if name in addresses:
                await _check_account(client, config.tonapi_base_url, addresses[name])
        if "nft" in addresses:
            await _check_nft_owner(
                client, config.tonapi_base_url, addresses["nft"], addresses["seller"]
            )

    await _check_database(config.DATABASE_URL)
    checks = [
        "TON Testnet endpoint reachable",
        f"escrow account reachable (…{_masked(addresses['ESCROW_ADDRESS'])})",
        f"fee account reachable (…{_masked(addresses['FEE_WALLET'])})",
        "PostgreSQL reachable and required schema tables present",
        "API environment contains no escrow mnemonic; custody and payout automation disabled",
    ]
    if "seller" in addresses:
        checks.append(f"seller Testnet account reachable (…{_masked(addresses['seller'])})")
    if "buyer" in addresses:
        checks.append(f"buyer Testnet account reachable (…{_masked(addresses['buyer'])})")
    if "nft" in addresses:
        checks.append(f"NFT is currently owned by seller (…{_masked(addresses['nft'])})")
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only SnapDeal TON Testnet preflight")
    parser.add_argument("--seller-wallet", help="Optional seller Testnet wallet address")
    parser.add_argument("--buyer-wallet", help="Optional buyer Testnet wallet address")
    parser.add_argument("--nft-address", help="Optional NFT item address; requires --seller-wallet")
    args = parser.parse_args()

    try:
        checks = asyncio.run(
            run_preflight(
                settings,
                seller_wallet=args.seller_wallet,
                buyer_wallet=args.buyer_wallet,
                nft_address=args.nft_address,
            )
        )
    except Exception as exc:
        print(f"PRE-FLIGHT FAILED: {exc}", file=sys.stderr)
        return 1

    print("SNAPDEAL TESTNET READ-ONLY PRE-FLIGHT: PASS")
    for check in checks:
        print(f"[OK] {check}")
    print("No transactions sent. No database rows changed. No signing wallet loaded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
