import unittest

from app.ton_service import addresses_equal, normalize_ton_address


class TonAddressValidationTests(unittest.TestCase):
    def test_normalizes_valid_friendly_address(self):
        address = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"
        self.assertEqual(normalize_ton_address(address), address)

    def test_rejects_address_embedded_in_arbitrary_text(self):
        address = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"
        with self.assertRaises(ValueError):
            normalize_ton_address(f"please send to {address}")

    def test_rejects_whitespace_inside_address_input(self):
        address = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"
        with self.assertRaises(ValueError):
            normalize_ton_address(f"{address} trailing")

    def test_invalid_addresses_never_compare_equal(self):
        self.assertFalse(addresses_equal("not-a-ton-address", "not-a-ton-address"))


if __name__ == "__main__":
    unittest.main()
