import unittest
from decimal import Decimal

from app.wallet_service import calculate_deposit_credit, deposit_amount_matches


class WalletFinancialTests(unittest.TestCase):
    def test_exact_deposit_amount_matches_at_nano_precision(self):
        self.assertTrue(deposit_amount_matches(Decimal("10.000000001"), Decimal("10.000000001")))
        self.assertFalse(deposit_amount_matches(Decimal("10.000000001"), Decimal("10")))
        self.assertFalse(deposit_amount_matches(Decimal("10"), None))

    def test_deposit_fee_and_credit_use_decimal_precision(self):
        fee, credited = calculate_deposit_credit(Decimal("10"), Decimal("0.5"))
        self.assertEqual(fee, Decimal("0.050000000"))
        self.assertEqual(credited, Decimal("9.950000000"))

    def test_non_positive_deposit_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_deposit_credit(Decimal("0"), Decimal("0.5"))


if __name__ == "__main__":
    unittest.main()
