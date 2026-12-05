import unittest
from unittest.mock import AsyncMock

from app.worker_main import (
    WORKER_ADVISORY_LOCK_ID,
    acquire_worker_lock,
    release_worker_lock,
)


class WorkerSingletonLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_acquires_and_holds_session_lock(self):
        connection = AsyncMock()
        connection.fetchval.return_value = True
        pool = AsyncMock()
        pool.acquire.return_value = connection

        result = await acquire_worker_lock(pool)

        self.assertIs(result, connection)
        connection.fetchval.assert_awaited_once_with(
            "SELECT pg_try_advisory_lock($1)", WORKER_ADVISORY_LOCK_ID
        )
        pool.release.assert_not_awaited()

    async def test_rejects_second_worker_and_returns_connection(self):
        connection = AsyncMock()
        connection.fetchval.return_value = False
        pool = AsyncMock()
        pool.acquire.return_value = connection

        with self.assertRaisesRegex(RuntimeError, "already holds"):
            await acquire_worker_lock(pool)

        pool.release.assert_awaited_once_with(connection)

    async def test_releases_session_lock_before_returning_connection(self):
        connection = AsyncMock()
        pool = AsyncMock()

        await release_worker_lock(pool, connection)

        connection.fetchval.assert_awaited_once_with(
            "SELECT pg_advisory_unlock($1)", WORKER_ADVISORY_LOCK_ID
        )
        pool.release.assert_awaited_once_with(connection)

    async def test_returns_connection_even_if_unlock_fails(self):
        connection = AsyncMock()
        connection.fetchval.side_effect = RuntimeError("connection lost")
        pool = AsyncMock()

        with self.assertRaisesRegex(RuntimeError, "connection lost"):
            await release_worker_lock(pool, connection)

        pool.release.assert_awaited_once_with(connection)


if __name__ == "__main__":
    unittest.main()
