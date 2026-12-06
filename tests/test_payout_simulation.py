import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

from app.config import settings
from app.ton_service import TonService


class SimulatedTonService(TonService):
    """In-memory TON adapter: no client, wallet, network, or signing operations."""

    def __init__(self, *, nft_owner="buyer-wallet", fail_seller_confirmation=False):
        super().__init__()
        self.calls = []
        self.nft_owner = nft_owner
        self.fail_seller_confirmation = fail_seller_confirmation

    async def transfer_nft(self, nft_address, destination_wallet):
        self.calls.append(("nft", nft_address, destination_wallet))
        return "simulated-nft-tx"

    async def verify_nft_transfer_received(
        self, nft_address, destination_wallet, *, expected_previous_owner, **kwargs
    ):
        self.calls.append(("nft-receipt-check", nft_address, destination_wallet))
        if destination_wallet != self.nft_owner:
            raise RuntimeError("buyer ownership is not confirmed by NFT receipt")
        return "simulated-nft-receipt"

    async def transfer_ton(self, destination_wallet, amount_ton, comment=""):
        self.calls.append(("ton", destination_wallet, amount_ton, comment))
        return f"simulated-{comment.rsplit(' ', 1)[-1]}-tx"

    async def verify_ton_transfer_received(
        self, destination_wallet, amount_ton, comment, **kwargs
    ):
        self.calls.append(("confirm-ton", destination_wallet, amount_ton, comment))
        if destination_wallet == "seller-wallet" and self.fail_seller_confirmation:
            raise RuntimeError("simulated seller transfer is not finalized")
        return "simulated-confirmation"


def simulation_patches(fee_wallet="fee-wallet"):
    stack = ExitStack()
    stack.enter_context(patch.object(settings, "FEE_WALLET", fee_wallet))
    stack.enter_context(patch(
        "app.ton_service.normalize_ton_address",
        side_effect=lambda address: address,
    ))
    stack.enter_context(patch(
        "app.ton_service.addresses_equal",
        side_effect=lambda left, right: left == right,
    ))
    stack.enter_context(patch("app.ton_service.asyncio.sleep", new=AsyncMock()))
    return stack


def sample_deal(**overrides):
    deal = {
        "deal_code": "SD-ABC123",
        "nft_address": "nft-address",
        "buyer_wallet": "buyer-wallet",
        "seller_wallet": "seller-wallet",
        "price_ton": "9.700000",
        "fee_ton": "0.300000",
    }
    deal.update(overrides)
    return deal


class PayoutDryRunSimulationTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_payout_runs_in_order_and_persists_each_step(self):
        service = SimulatedTonService()
        persisted = []

        async def persist_step(step, tx_hash):
            persisted.append((step, tx_hash))

        with simulation_patches():
            result = await service.execute_atomic_payout(
                sample_deal(), on_step=persist_step
            )

        self.assertEqual(
            result,
            ("simulated-nft-tx", "simulated-payout-tx", "simulated-fee-tx"),
        )
        self.assertEqual(
            [call[0] for call in service.calls],
            ["nft", "nft-receipt-check", "ton", "confirm-ton", "ton", "confirm-ton"],
        )
        self.assertEqual(
            [step for step, _ in persisted], ["nft", "seller", "fee"]
        )
        self.assertIsNone(service._wallet)
        self.assertIsNone(service._client)

    async def test_nft_owner_mismatch_stops_before_seller_or_fee_transfer(self):
        service = SimulatedTonService(nft_owner="someone-else")

        with simulation_patches():
            with self.assertRaisesRegex(RuntimeError, "buyer ownership is not confirmed"):
                await service.execute_atomic_payout(sample_deal())

        self.assertEqual([call[0] for call in service.calls], ["nft", "nft-receipt-check"])

    async def test_unconfirmed_seller_transfer_stops_before_fee_transfer(self):
        service = SimulatedTonService(fail_seller_confirmation=True)

        with simulation_patches():
            with self.assertRaisesRegex(RuntimeError, "not finalized"):
                await service.execute_atomic_payout(sample_deal())

        self.assertEqual(
            [call[0] for call in service.calls],
            ["nft", "nft-receipt-check", "ton", "confirm-ton"],
        )

    async def test_missing_fee_wallet_fails_before_any_transfer(self):
        service = SimulatedTonService()

        with simulation_patches(fee_wallet=""):
            with self.assertRaisesRegex(RuntimeError, "FEE_WALLET is not configured"):
                await service.execute_atomic_payout(sample_deal())

        self.assertEqual(service.calls, [])
        self.assertIsNone(service._wallet)

    async def test_zero_fee_skips_fee_transfer_but_keeps_seller_confirmation(self):
        service = SimulatedTonService()

        with simulation_patches(fee_wallet=""):
            result = await service.execute_atomic_payout(
                sample_deal(fee_ton="0")
            )

        self.assertEqual(result, ("simulated-nft-tx", "simulated-payout-tx", "skipped"))
        self.assertEqual(
            [call[0] for call in service.calls],
            ["nft", "nft-receipt-check", "ton", "confirm-ton"],
        )


    async def test_unconfirmed_fee_transfer_fails_closed_after_persisting_submission(self):
        class FeeReceiptFailureService(SimulatedTonService):
            async def verify_ton_transfer_received(
                self, destination_wallet, amount_ton, comment, **kwargs
            ):
                self.calls.append(("confirm-ton", destination_wallet, amount_ton, comment))
                if destination_wallet == "fee-wallet":
                    raise RuntimeError("simulated fee transfer is not finalized")
                return "simulated-seller-confirmation"

        service = FeeReceiptFailureService()
        persisted = []

        async def persist_step(step, tx_hash):
            persisted.append((step, tx_hash))

        with simulation_patches():
            with self.assertRaisesRegex(RuntimeError, "fee transfer is not finalized"):
                await service.execute_atomic_payout(sample_deal(), on_step=persist_step)

        self.assertEqual(
            [call[0] for call in service.calls],
            ["nft", "nft-receipt-check", "ton", "confirm-ton", "ton", "confirm-ton"],
        )
        self.assertEqual(
            [step for step, _ in persisted], ["nft", "seller", "fee"]
        )
        self.assertEqual(persisted[-1], ("fee", "simulated-fee-tx"))
        self.assertIsNone(service._wallet)
        self.assertIsNone(service._client)


    async def test_persistence_failure_after_nft_submission_stops_all_later_transfers(self):
        service = SimulatedTonService()

        async def fail_persist(step, tx_hash):
            raise RuntimeError("simulated database persistence failure")

        with simulation_patches():
            with self.assertRaisesRegex(RuntimeError, "database persistence failure"):
                await service.execute_atomic_payout(
                    sample_deal(), on_step=fail_persist
                )

        self.assertEqual([call[0] for call in service.calls], ["nft"])
        self.assertIsNone(service._wallet)
        self.assertIsNone(service._client)



if __name__ == "__main__":
    unittest.main()
