CREATE TABLE IF NOT EXISTS users (
    id BIGINT PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    wallet_address TEXT,
    deals_completed INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS deals (
    id SERIAL PRIMARY KEY,
    deal_code VARCHAR(16) UNIQUE NOT NULL,
    creator_id BIGINT NOT NULL REFERENCES users(id),
    creator_role VARCHAR(16) NOT NULL CHECK (creator_role IN ('seller', 'buyer')),
    seller_id BIGINT REFERENCES users(id),
    buyer_id BIGINT REFERENCES users(id),
    seller_wallet TEXT,
    buyer_wallet TEXT,

    nft_address TEXT NOT NULL,
    collection_address TEXT,
    nft_name TEXT NOT NULL DEFAULT 'TON NFT',
    nft_collection_name TEXT,
    nft_image TEXT,
    nft_verified BOOLEAN NOT NULL DEFAULT FALSE,

    price_ton NUMERIC(18, 6) NOT NULL,
    fee_ton NUMERIC(18, 6) NOT NULL,
    gas_reserve_ton NUMERIC(18, 6) NOT NULL DEFAULT 0.15,
    total_buyer_ton NUMERIC(18, 6) NOT NULL,

    terms_note TEXT,
    ai_risk_score INT,
    ai_risk_level VARCHAR(16),
    ai_summary TEXT,

    status VARCHAR(32) NOT NULL DEFAULT 'created',
    nft_deposit_tx TEXT,
    payment_tx TEXT,
    nft_payout_tx TEXT,
    ton_payout_tx TEXT,
    fee_payout_tx TEXT,
    refund_tx TEXT,

    step_expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_deals_status ON deals(status);
CREATE INDEX IF NOT EXISTS idx_deals_seller ON deals(seller_id);
CREATE INDEX IF NOT EXISTS idx_deals_buyer ON deals(buyer_id);
CREATE INDEX IF NOT EXISTS idx_deals_nft ON deals(nft_address);

CREATE TABLE IF NOT EXISTS transactions_log (
    id SERIAL PRIMARY KEY,
    tx_hash TEXT UNIQUE NOT NULL,
    deal_code VARCHAR(16) REFERENCES deals(deal_code),
    direction VARCHAR(24) NOT NULL,
    amount_ton NUMERIC(18, 6),
    details TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS deal_messages (
    id SERIAL PRIMARY KEY,
    deal_code VARCHAR(16) NOT NULL REFERENCES deals(deal_code) ON DELETE CASCADE,
    sender_id BIGINT,
    sender_role VARCHAR(16) NOT NULL,
    message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_deal_messages_code ON deal_messages(deal_code, created_at);
