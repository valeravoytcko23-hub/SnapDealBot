import json
import unittest
from unittest.mock import patch

from app.main import health


class _Connection:
    def __init__(self, fail=False):
        self.fail = fail

    async def fetchval(self, query):
        if self.fail:
            raise RuntimeError("database unavailable")
        return 1


class _Acquire:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Pool:
    def __init__(self, connection):
        self.connection = connection

    def acquire(self):
        return _Acquire(self.connection)


class HealthReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_is_not_ready_without_database_pool(self):
        with patch("app.main.db.pool", None):
            response = await health()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.body)["status"], "not_ready")

    async def test_health_is_not_ready_when_database_query_fails(self):
        with patch("app.main.db.pool", _Pool(_Connection(fail=True))):
            response = await health()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            json.loads(response.body)["reason"],
            "database_unavailable",
        )

    async def test_health_is_ready_when_database_query_succeeds(self):
        with patch("app.main.db.pool", _Pool(_Connection())):
            response = await health()

        self.assertEqual(response["status"], "ok")


if __name__ == "__main__":
    unittest.main()
