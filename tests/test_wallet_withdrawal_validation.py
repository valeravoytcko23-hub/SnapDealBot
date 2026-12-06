import unittest
from decimal import Decimal

from app.wallet_service import WalletService


class WalletWithdrawalAddressValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_destination_is_rejected_before_database_access(self):
        service = WalletService()
        for destination in ("", "not-a-ton-address", "0:" + "zz" * 32, " "):
            with self.subTest(destination=destination):
                with self.assertRaises(ValueError):
                    await service.request_withdrawal(
                        user_id=1,
                        amount=Decimal("1"),
                        destination=destination,
                    )

    async def test_valid_raw_ton_address_passes_validation(self):
        service = WalletService()
        with self.assertRaisesRegex(RuntimeError, "Wallet database is not initialized"):
            await service.request_withdrawal(
                user_id=1,
                amount=Decimal("1"),
                destination="0:" + "12" * 32,
            )


if __name__ == "__main__":
    unittest.main()
