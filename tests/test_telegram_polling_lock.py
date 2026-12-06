import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.main import (
    TELEGRAM_POLLING_ADVISORY_LOCK_ID,
    release_telegram_polling_lock,
    try_acquire_telegram_polling_lock,
)


class TelegramPollingLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_acquires_and_holds_session_connection(self):
        connection = SimpleNamespace(fetchval=AsyncMock(return_value=True))
        pool = SimpleNamespace(
            acquire=AsyncMock(return_value=connection),
            release=AsyncMock(),
        )

        result = await try_acquire_telegram_polling_lock(pool)

        self.assertIs(result, connection)
        connection.fetchval.assert_awaited_once_with(
            "SELECT pg_try_advisory_lock($1)", TELEGRAM_POLLING_ADVISORY_LOCK_ID
        )
        pool.release.assert_not_awaited()

    async def test_releases_connection_when_another_instance_owns_lock(self):
        connection = SimpleNamespace(fetchval=AsyncMock(return_value=False))
        pool = SimpleNamespace(
            acquire=AsyncMock(return_value=connection),
            release=AsyncMock(),
        )

        result = await try_acquire_telegram_polling_lock(pool)

        self.assertIsNone(result)
        pool.release.assert_awaited_once_with(connection)

    async def test_unlocks_before_returning_connection_to_pool(self):
        connection = SimpleNamespace(fetchval=AsyncMock(return_value=True))
        pool = SimpleNamespace(release=AsyncMock())

        await release_telegram_polling_lock(pool, connection)

        connection.fetchval.assert_awaited_once_with(
            "SELECT pg_advisory_unlock($1)", TELEGRAM_POLLING_ADVISORY_LOCK_ID
        )
        pool.release.assert_awaited_once_with(connection)

    async def test_releases_connection_if_lock_query_fails(self):
        connection = SimpleNamespace(fetchval=AsyncMock(side_effect=RuntimeError("db error")))
        pool = SimpleNamespace(
            acquire=AsyncMock(return_value=connection),
            release=AsyncMock(),
        )

        with self.assertRaisesRegex(RuntimeError, "db error"):
            await try_acquire_telegram_polling_lock(pool)

        pool.release.assert_awaited_once_with(connection)


if __name__ == "__main__":
    unittest.main()
