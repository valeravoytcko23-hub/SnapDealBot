from decimal import Decimal

from app.config import Settings


def test_flat_commission_is_three_percent_for_all_deal_sizes():
    settings = Settings(_env_file=None)
    assert settings.COMMISSION_PERCENT == Decimal("3.0")
    assert settings.calculate_deal_amounts(Decimal("1"))["fee_ton"] == Decimal("0.030000")
    assert settings.calculate_deal_amounts(Decimal("10"))["fee_ton"] == Decimal("0.300000")
    assert settings.calculate_deal_amounts(Decimal("300"))["fee_ton"] == Decimal("9.000000")
    assert settings.calculate_deal_amounts(Decimal("300.0001"))["fee_ton"] == Decimal("9.000003")
    assert settings.calculate_deal_amounts(Decimal("1000"))["fee_ton"] == Decimal("30.000000")


def test_flat_commission_has_no_minimum_fee():
    settings = Settings(_env_file=None)
    assert settings.calculate_deal_amounts(Decimal("0.1"))["fee_ton"] == Decimal("0.003000")
    assert settings.calculate_deal_amounts(Decimal("0.01"))["fee_ton"] == Decimal("0.000300")


def test_commission_and_gas_are_separate_and_total_is_correct():
    settings = Settings(_env_file=None)
    amounts = settings.calculate_deal_amounts(Decimal("100"))
    assert amounts["fee_ton"] == Decimal("3.0000")
    assert amounts["gas_reserve_ton"] == Decimal("0.15")
    assert amounts["total_buyer_ton"] == Decimal("103.150000")


def test_non_positive_deal_price_is_rejected():
    settings = Settings(_env_file=None)
    for value in (Decimal("0"), Decimal("-1")):
        try:
            settings.calculate_deal_amounts(value)
        except ValueError as exc:
            assert "positive" in str(exc)
        else:
            raise AssertionError("Expected non-positive deal price to be rejected")
