from app.worker import _address_value


def test_address_value_accepts_tonapi_object():
    assert _address_value({"address": "EQabc"}) == "EQabc"


def test_address_value_accepts_string():
    assert _address_value("EQabc") == "EQabc"


def test_address_value_handles_empty_values():
    assert _address_value(None) == ""
    assert _address_value({}) == ""
