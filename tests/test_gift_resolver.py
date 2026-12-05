from app.gift_resolver import classify_nft_input, parse_telegram_gift_link


def test_parse_telegram_gift_url():
    assert parse_telegram_gift_link("https://t.me/nft/PoolFloat-46750") == "PoolFloat-46750"


def test_parse_telegram_gift_without_scheme():
    assert parse_telegram_gift_link("t.me/nft/PoolFloat-46750") == "PoolFloat-46750"


def test_reject_untrusted_hosts_and_paths():
    assert parse_telegram_gift_link("https://evil.example/nft/PoolFloat-46750") is None
    assert parse_telegram_gift_link("https://t.me/someuser") is None
    assert parse_telegram_gift_link("https://t.me/nft/a/b") is None


def test_classify_telegram_gift():
    assert classify_nft_input("t.me/nft/PoolFloat-46750") == ("telegram_gift", "PoolFloat-46750")
