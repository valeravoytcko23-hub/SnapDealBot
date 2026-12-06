import base64
import time
import unittest

from nacl.signing import SigningKey

from app.wallet_proof import ton_connect_message_hash, verify_ton_connect_proof


class TonConnectProofTests(unittest.TestCase):
    def setUp(self):
        self.address = "0:" + "12" * 32
        self.domain = "snapdeal.example"
        self.payload = "one-time-server-challenge-value"
        self.timestamp = int(time.time())
        self.signing_key = SigningKey.generate()
        digest = ton_connect_message_hash(
            self.address, self.domain, self.timestamp, self.payload
        )
        self.signature = base64.b64encode(
            self.signing_key.sign(digest).signature
        ).decode("ascii")
        self.public_key = self.signing_key.verify_key.encode().hex()
        self.domain_object = {
            "lengthBytes": len(self.domain.encode("utf-8")),
            "value": self.domain,
        }

    def test_accepts_valid_ton_connect_proof(self):
        verify_ton_connect_proof(
            address=self.address,
            payload=self.payload,
            timestamp=self.timestamp,
            domain=self.domain_object,
            expected_domain=self.domain,
            signature_b64=self.signature,
            public_key_hex=self.public_key,
        )

    def test_rejects_signature_for_another_payload(self):
        with self.assertRaises(ValueError):
            verify_ton_connect_proof(
                address=self.address,
                payload=self.payload + "-changed",
                timestamp=self.timestamp,
                domain=self.domain_object,
                expected_domain=self.domain,
                signature_b64=self.signature,
                public_key_hex=self.public_key,
            )

    def test_rejects_domain_mismatch(self):
        with self.assertRaises(ValueError):
            verify_ton_connect_proof(
                address=self.address,
                payload=self.payload,
                timestamp=self.timestamp,
                domain=self.domain_object,
                expected_domain="attacker.example",
                signature_b64=self.signature,
                public_key_hex=self.public_key,
            )

    def test_rejects_expired_proof(self):
        with self.assertRaises(ValueError):
            verify_ton_connect_proof(
                address=self.address,
                payload=self.payload,
                timestamp=self.timestamp - 301,
                domain=self.domain_object,
                expected_domain=self.domain,
                signature_b64=self.signature,
                public_key_hex=self.public_key,
            )


if __name__ == "__main__":
    unittest.main()
