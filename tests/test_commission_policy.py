from decimal import Decimal

from app.config import Settings


def test_commission_at_or_below_300_uses_five_percent_and_minimum():
    settings = Settings(_env_file=None)
    assert settings.calculate_deal_amounts(Decimal("1"))["fee_ton"] == Decimal("0.5000")
    assert settings.calculate_deal_amounts(Decimal("10"))["fee_ton"] == Decimal("0.5000")
    assert settings.calculate_deal_amounts(Decimal("300"))["fee_ton"] == Decimal("15.0000")


def test_commission_above_300_uses_seven_percent_without_lower_tier_minimum():
    settings = Settings(_env_file=None)
    assert settings.calculate_deal_amounts(Decimal("300.0001"))["fee_ton"] == Decimal("21.0001")
    assert settings.calculate_deal_amounts(Decimal("500"))["fee_ton"] == Decimal("35.0000")


def test_commission_and_gas_are_separate_and_total_is_correct():
    settings = Settings(_env_file=None)
    amounts = settings.calculate_deal_amounts(Decimal("100"))
    assert amounts["fee_ton"] == Decimal("5.0000")
    assert amounts["gas_reserve_ton"] == Decimal("0.15")
    assert amounts["total_buyer_ton"] == Decimal("105.1500")


def test_non_positive_deal_price_is_rejected():
    settings = Settings(_env_file=None)
    for value in (Decimal("0"), Decimal("-1")):
        try:
            settings.calculate_deal_amounts(value)
        except ValueError as exc:
            assert "positive" in str(exc)
        else:
            raise AssertionError("Expected non-positive deal price to be rejected")
