import unittest
from unittest.mock import AsyncMock, patch

from app.ton_service import TonService


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class TonEventPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_page_starts_from_latest_and_descending(self):
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = False
        fake_client.get.return_value = FakeResponse({"events": [{"lt": 10}]})

        service = TonService()
        service._escrow_address = "EQtest"
        with patch("app.ton_service.settings.TONAPI_KEY", "test-key"), patch(
            "app.ton_service.httpx.AsyncClient", return_value=fake_client
        ):
            events = await service.fetch_escrow_events(limit=500)

        self.assertEqual(events, [{"lt": 10}])
        self.assertEqual(fake_client.get.await_args.kwargs["params"], {
            "limit": 100,
            "sort_order": "desc",
        })

    async def test_incremental_page_uses_after_lt_and_ascending(self):
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = False
        fake_client.get.return_value = FakeResponse({"events": [{"lt": 11}]})

        service = TonService()
        service._escrow_address = "EQtest"
        with patch("app.ton_service.settings.TONAPI_KEY", "test-key"), patch(
            "app.ton_service.httpx.AsyncClient", return_value=fake_client
        ):
            events = await service.fetch_escrow_events(after_lt=10)

        self.assertEqual(events, [{"lt": 11}])
        self.assertEqual(fake_client.get.await_args.kwargs["params"], {
            "limit": 100,
            "after_lt": 10,
            "sort_order": "asc",
        })


if __name__ == "__main__":
    unittest.main()
