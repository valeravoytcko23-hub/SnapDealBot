import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.main import DealReviewRequest, api_create_deal_review


ROOT = Path(__file__).resolve().parents[1]


class DealReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_review_endpoint_records_validated_review(self):
        result = {
            "review": {"id": 7, "rating": 5, "comment": "Отличная сделка"},
            "reviewee_id": 2002,
            "review_count": 3,
            "average_rating": "4.67",
        }
        with patch("app.main.db.create_deal_review", new=AsyncMock(return_value=result)) as create:
            response = await api_create_deal_review(
                "SD-ABC123",
                DealReviewRequest(rating=5, comment="Отличная сделка"),
                {"id": 1001},
            )
        create.assert_awaited_once_with("SD-ABC123", 1001, 5, "Отличная сделка")
        self.assertEqual(response["review_count"], 3)
        self.assertEqual(response["average_rating"], "4.67")

    async def test_duplicate_or_ineligible_review_returns_client_error(self):
        with patch(
            "app.main.db.create_deal_review",
            new=AsyncMock(side_effect=ValueError("Вы уже оставили отзыв по этой сделке")),
        ):
            with self.assertRaises(HTTPException) as raised:
                await api_create_deal_review(
                    "SD-ABC123", DealReviewRequest(rating=4), {"id": 1001}
                )
        self.assertEqual(raised.exception.status_code, 400)

    def test_schema_limits_reviews_to_one_per_reviewer_and_rating_range(self):
        schema = (ROOT / "schema.sql").read_text(encoding="utf-8")
        table = schema.split("CREATE TABLE IF NOT EXISTS deal_reviews", 1)[1].split(");", 1)[0]
        self.assertIn("CHECK (rating BETWEEN 1 AND 5)", table)
        self.assertIn("UNIQUE (deal_code, reviewer_id)", table)
        self.assertIn("CHECK (reviewer_id <> reviewee_id)", table)
        self.assertIn("REFERENCES deals(deal_code)", table)

    def test_reputation_query_returns_limited_public_feedback_only(self):
        source = (ROOT / "app/database.py").read_text(encoding="utf-8")
        method = source.split("async def get_user_reputation", 1)[1].split("async def get_deal_review_context", 1)[0]
        self.assertIn("LIMIT 10", method)
        self.assertIn("reviewer_name", method)
        self.assertIn("r.comment", method)
        self.assertNotIn("wallet_address", method)
        self.assertNotIn('"reviewer_id": item', method)

    def test_database_review_requires_completed_deal_and_participant(self):
        source = (ROOT / "app/database.py").read_text(encoding="utf-8")
        method = source.split("async def create_deal_review", 1)[1].split("async def get_deal", 1)[0]
        self.assertIn('deal["status"] != "completed"', method)
        self.assertIn("reviewer_id == deal[\"seller_id\"]", method)
        self.assertIn("reviewer_id == deal[\"buyer_id\"]", method)
        self.assertIn("ON CONFLICT(deal_code,reviewer_id) DO NOTHING", method)


if __name__ == "__main__":
    unittest.main()
