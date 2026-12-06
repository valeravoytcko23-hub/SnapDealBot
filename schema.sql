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

-- One counterparty review per participant per completed deal.
CREATE TABLE IF NOT EXISTS deal_reviews (
    id BIGSERIAL PRIMARY KEY,
    deal_code VARCHAR(16) NOT NULL REFERENCES deals(deal_code) ON DELETE CASCADE,
    reviewer_id BIGINT NOT NULL REFERENCES users(id),
    reviewee_id BIGINT NOT NULL REFERENCES users(id),
    rating SMALLINT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment TEXT NOT NULL DEFAULT '' CHECK (char_length(comment) <= 1000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT deal_reviews_no_self_review CHECK (reviewer_id <> reviewee_id),
    CONSTRAINT deal_reviews_one_per_reviewer UNIQUE (deal_code, reviewer_id)
);
CREATE INDEX IF NOT EXISTS idx_deal_reviews_reviewee_time
    ON deal_reviews(reviewee_id, created_at DESC);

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


-- SnapDeal wallet, audit ledger, disputes and referrals.
ALTER TABLE users ADD COLUMN IF NOT EXISTS referral_code VARCHAR(20);
ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT REFERENCES users(id);
ALTER TABLE users ADD COLUMN IF NOT EXISTS vip_tier VARCHAR(16) NOT NULL DEFAULT 'standard';

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code ON users(referral_code) WHERE referral_code IS NOT NULL;

CREATE TABLE IF NOT EXISTS wallet_accounts (
    user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    available_ton NUMERIC(24,9) NOT NULL DEFAULT 0 CHECK (available_ton >= 0),
    locked_ton NUMERIC(24,9) NOT NULL DEFAULT 0 CHECK (locked_ton >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS wallet_deposit_intents (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    memo VARCHAR(40) NOT NULL UNIQUE,
    status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','credited','expired','under_review')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wallet_deposit_intents_pending ON wallet_deposit_intents(memo, status);

CREATE TABLE IF NOT EXISTS wallet_deposits (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    intent_id BIGINT NOT NULL UNIQUE REFERENCES wallet_deposit_intents(id),
    chain_tx_id TEXT NOT NULL UNIQUE,
    sender_wallet TEXT,
    gross_ton NUMERIC(24,9) NOT NULL,
    fee_ton NUMERIC(24,9) NOT NULL,
    credited_ton NUMERIC(24,9) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS wallet_withdrawals (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    amount_ton NUMERIC(24,9) NOT NULL CHECK (amount_ton > 0),
    destination_wallet TEXT NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'pending_review'
      CHECK (status IN ('pending_review','approved','processing','paid','rejected','manual_review')),
    payout_tx TEXT UNIQUE,
    reviewed_by BIGINT REFERENCES users(id),
    review_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- Upgrade older installations once; avoid dropping/revalidating this constraint on every startup.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'wallet_withdrawals'::regclass
          AND conname = 'wallet_withdrawals_status_check'
          AND pg_get_constraintdef(oid) LIKE '%processing%'
    ) THEN
        ALTER TABLE wallet_withdrawals DROP CONSTRAINT IF EXISTS wallet_withdrawals_status_check;
        ALTER TABLE wallet_withdrawals
            ADD CONSTRAINT wallet_withdrawals_status_check
            CHECK (status IN ('pending_review','approved','processing','paid','rejected','manual_review')) NOT VALID;
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'wallet_withdrawals'::regclass
          AND conname = 'wallet_withdrawals_status_check'
          AND NOT convalidated
    ) THEN
        ALTER TABLE wallet_withdrawals VALIDATE CONSTRAINT wallet_withdrawals_status_check;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_wallet_withdrawals_status ON wallet_withdrawals(status, created_at);

CREATE TABLE IF NOT EXISTS wallet_ledger (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    entry_type VARCHAR(32) NOT NULL,
    available_delta NUMERIC(24,9) NOT NULL DEFAULT 0,
    locked_delta NUMERIC(24,9) NOT NULL DEFAULT 0,
    reference_type VARCHAR(24),
    reference_id TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user_time ON wallet_ledger(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS deal_disputes (
    id BIGSERIAL PRIMARY KEY,
    deal_code VARCHAR(16) NOT NULL UNIQUE REFERENCES deals(deal_code),
    opened_by BIGINT NOT NULL REFERENCES users(id),
    reason TEXT NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved','rejected')),
    resolution TEXT,
    resolved_by BIGINT REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS referral_rewards (
    id BIGSERIAL PRIMARY KEY,
    referrer_id BIGINT NOT NULL REFERENCES users(id),
    referred_id BIGINT NOT NULL REFERENCES users(id),
    deal_code VARCHAR(16) NOT NULL REFERENCES deals(deal_code),
    amount_ton NUMERIC(24,9) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(referrer_id, referred_id, deal_code)
);

ALTER TABLE deals ADD COLUMN IF NOT EXISTS payment_source VARCHAR(16) NOT NULL DEFAULT 'chain';
ALTER TABLE deals ADD COLUMN IF NOT EXISTS payout_state VARCHAR(24) NOT NULL DEFAULT 'none';

CREATE TABLE IF NOT EXISTS wallet_platform_account (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    balance_ton NUMERIC(24,9) NOT NULL DEFAULT 0
);
INSERT INTO wallet_platform_account(id) VALUES(1) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS wallet_platform_ledger (
    id BIGSERIAL PRIMARY KEY,
    entry_type VARCHAR(32) NOT NULL,
    amount_ton NUMERIC(24,9) NOT NULL,
    reference_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE deals ADD COLUMN IF NOT EXISTS payout_error TEXT;
ALTER TABLE deals ADD COLUMN IF NOT EXISTS payout_reviewed_by BIGINT REFERENCES users(id);


-- Financial workflow hardening: bind each deposit intent to an exact amount,
-- preserve unmatched/mismatched transfers for reconciliation, and make withdrawal
-- processing idempotent across worker restarts.
ALTER TABLE wallet_deposit_intents
    ADD COLUMN IF NOT EXISTS expected_ton NUMERIC(24,9);

CREATE TABLE IF NOT EXISTS wallet_deposit_reviews (
    id BIGSERIAL PRIMARY KEY,
    intent_id BIGINT REFERENCES wallet_deposit_intents(id),
    memo VARCHAR(40) NOT NULL,
    chain_tx_id TEXT NOT NULL UNIQUE,
    sender_wallet TEXT,
    received_ton NUMERIC(24,9) NOT NULL,
    expected_ton NUMERIC(24,9),
    reason TEXT NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending_review'
      CHECK (status IN ('pending_review','credited','refunded','rejected')),
    reviewed_by BIGINT REFERENCES users(id),
    review_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_wallet_deposit_reviews_status
    ON wallet_deposit_reviews(status, created_at);

ALTER TABLE deal_disputes
    ADD COLUMN IF NOT EXISTS previous_deal_status VARCHAR(32);
ALTER TABLE deal_disputes
    ADD COLUMN IF NOT EXISTS decision VARCHAR(32);


-- Durable TON event ingestion checkpoint and idempotency registry.
CREATE TABLE IF NOT EXISTS ton_event_checkpoints (
    network VARCHAR(16) NOT NULL,
    account TEXT NOT NULL,
    last_lt BIGINT NOT NULL DEFAULT 0,
    last_event_id TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (network, account)
);

CREATE TABLE IF NOT EXISTS ton_processed_events (
    event_id TEXT PRIMARY KEY,
    network VARCHAR(16) NOT NULL,
    account TEXT NOT NULL,
    event_lt BIGINT NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ton_processed_events_account_lt
    ON ton_processed_events(network, account, event_lt);


-- Durable low-level TON transaction evidence inbox. Rows are review-only:
-- ingestion must never credit a wallet, mark a deal paid, or trigger payouts.
CREATE TABLE IF NOT EXISTS ton_transaction_inbox (
    id BIGSERIAL PRIMARY KEY,
    network VARCHAR(16) NOT NULL,
    account TEXT NOT NULL,
    transaction_hash TEXT NOT NULL,
    transaction_lt BIGINT NOT NULL,
    raw_transaction JSONB NOT NULL,
    decoded_candidate JSONB,
    status VARCHAR(24) NOT NULL DEFAULT 'pending_review'
      CHECK (status IN ('pending_review','verified','rejected','manual_review')),
    review_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewed_at TIMESTAMPTZ,
    UNIQUE(network, account, transaction_hash),
    UNIQUE(network, account, transaction_lt)
);
CREATE INDEX IF NOT EXISTS idx_ton_transaction_inbox_review
    ON ton_transaction_inbox(status, created_at);

CREATE TABLE IF NOT EXISTS ton_transaction_checkpoints (
    network VARCHAR(16) NOT NULL,
    account TEXT NOT NULL,
    last_lt BIGINT NOT NULL DEFAULT 0,
    last_transaction_hash TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (network, account)
);

-- Restore the original case of historical Base64 TON hashes. Earlier versions
-- lowercased every hash even though Base64 TON hashes are case-sensitive.
-- Hex hashes remain normalized to lowercase. Ambiguous collisions are left
-- untouched for manual reconciliation rather than violating the inbox key.
WITH candidates AS (
    SELECT id, network, account,
           CASE
             WHEN raw_transaction->>'hash' ~* '^0x[0-9a-f]{64}

ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS trace_snapshot JSONB,
    ADD COLUMN IF NOT EXISTS trace_finality JSONB,
    ADD COLUMN IF NOT EXISTS trace_is_finalized BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS trace_review_reason TEXT;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS nft_current_owner TEXT,
    ADD COLUMN IF NOT EXISTS nft_owner_verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS nft_owner_review_reason TEXT;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS matched_deal_code VARCHAR(32),
    ADD COLUMN IF NOT EXISTS deal_match_status VARCHAR(24),
    ADD COLUMN IF NOT EXISTS deal_match_reason TEXT;
CREATE INDEX IF NOT EXISTS idx_ton_inbox_deal_match
    ON ton_transaction_inbox(network, account, deal_match_status, transaction_lt);

 
-- Short-lived, single-use TON Connect ownership challenges.
CREATE TABLE IF NOT EXISTS wallet_proof_challenges (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wallet_address TEXT,
    payload TEXT NOT NULL UNIQUE,
    domain TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_wallet_proof_challenges_active
    ON wallet_proof_challenges(user_id, wallet_address, expires_at)
    WHERE consumed_at IS NULL;

ALTER TABLE wallet_proof_challenges ALTER COLUMN wallet_address DROP NOT NULL;

 
-- Distinguish historically stored wallet addresses from cryptographically verified ownership.
ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_verified BOOLEAN NOT NULL DEFAULT FALSE;


-- Fast worker polling for queued NFT refunds.
CREATE INDEX IF NOT EXISTS idx_deals_refund_queue
    ON deals(updated_at)
    WHERE status='refund_requested';


-- Participant-visible dispute discussion. Evidence is append-only text for now;
-- binary attachments will use a separately configured private object store.
CREATE TABLE IF NOT EXISTS deal_dispute_messages (
    id BIGSERIAL PRIMARY KEY,
    dispute_id BIGINT NOT NULL REFERENCES deal_disputes(id),
    sender_id BIGINT NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_deal_dispute_messages_dispute_time
    ON deal_dispute_messages(dispute_id, created_at, id);


-- Append-only operator audit trail for privileged financial and dispute actions.
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id BIGSERIAL PRIMARY KEY,
    admin_user_id BIGINT NOT NULL REFERENCES users(id),
    action VARCHAR(64) NOT NULL,
    target_type VARCHAR(32) NOT NULL,
    target_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_log_time ON admin_audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_admin_audit_log_target ON admin_audit_log(target_type,target_id,created_at DESC);


-- Establish a one-time opening-balance baseline for accounts created before ledger coverage.
INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id,details)
SELECT a.user_id,'opening_balance',a.available_ton,a.locked_ton,
       'opening-balance:' || a.user_id::text,'account',a.user_id::text,
       jsonb_build_object('migration','ledger-reconciliation-baseline')
FROM wallet_accounts a
WHERE NOT EXISTS (SELECT 1 FROM wallet_ledger l WHERE l.user_id=a.user_id)
ON CONFLICT (idempotency_key) DO NOTHING;

INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
SELECT 'opening_balance',p.balance_ton,'platform-account','platform-opening-balance'
FROM wallet_platform_account p
WHERE p.id=1
  AND NOT EXISTS (SELECT 1 FROM wallet_platform_ledger)
ON CONFLICT (idempotency_key) DO NOTHING;


-- Independent approvals for high-value user withdrawals. A distinct second admin is required.
CREATE TABLE IF NOT EXISTS wallet_withdrawal_approvals (
    id BIGSERIAL PRIMARY KEY,
    withdrawal_id BIGINT NOT NULL REFERENCES wallet_withdrawals(id),
    admin_user_id BIGINT NOT NULL REFERENCES users(id),
    note TEXT NOT NULL DEFAULT '',
    tx_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(withdrawal_id, admin_user_id)
);
CREATE INDEX IF NOT EXISTS idx_withdrawal_approvals_withdrawal
    ON wallet_withdrawal_approvals(withdrawal_id, created_at);

ALTER TABLE wallet_withdrawal_approvals ADD COLUMN IF NOT EXISTS tx_hash TEXT;

               THEN lower(substr(raw_transaction->>'hash', 3))
             WHEN raw_transaction->>'hash' ~* '^[0-9a-f]{64}

ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS trace_snapshot JSONB,
    ADD COLUMN IF NOT EXISTS trace_finality JSONB,
    ADD COLUMN IF NOT EXISTS trace_is_finalized BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS trace_review_reason TEXT;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS nft_current_owner TEXT,
    ADD COLUMN IF NOT EXISTS nft_owner_verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS nft_owner_review_reason TEXT;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS matched_deal_code VARCHAR(32),
    ADD COLUMN IF NOT EXISTS deal_match_status VARCHAR(24),
    ADD COLUMN IF NOT EXISTS deal_match_reason TEXT;
CREATE INDEX IF NOT EXISTS idx_ton_inbox_deal_match
    ON ton_transaction_inbox(network, account, deal_match_status, transaction_lt);

 
-- Short-lived, single-use TON Connect ownership challenges.
CREATE TABLE IF NOT EXISTS wallet_proof_challenges (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wallet_address TEXT,
    payload TEXT NOT NULL UNIQUE,
    domain TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_wallet_proof_challenges_active
    ON wallet_proof_challenges(user_id, wallet_address, expires_at)
    WHERE consumed_at IS NULL;

ALTER TABLE wallet_proof_challenges ALTER COLUMN wallet_address DROP NOT NULL;

 
-- Distinguish historically stored wallet addresses from cryptographically verified ownership.
ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_verified BOOLEAN NOT NULL DEFAULT FALSE;


-- Fast worker polling for queued NFT refunds.
CREATE INDEX IF NOT EXISTS idx_deals_refund_queue
    ON deals(updated_at)
    WHERE status='refund_requested';


-- Participant-visible dispute discussion. Evidence is append-only text for now;
-- binary attachments will use a separately configured private object store.
CREATE TABLE IF NOT EXISTS deal_dispute_messages (
    id BIGSERIAL PRIMARY KEY,
    dispute_id BIGINT NOT NULL REFERENCES deal_disputes(id),
    sender_id BIGINT NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_deal_dispute_messages_dispute_time
    ON deal_dispute_messages(dispute_id, created_at, id);


-- Append-only operator audit trail for privileged financial and dispute actions.
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id BIGSERIAL PRIMARY KEY,
    admin_user_id BIGINT NOT NULL REFERENCES users(id),
    action VARCHAR(64) NOT NULL,
    target_type VARCHAR(32) NOT NULL,
    target_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_log_time ON admin_audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_admin_audit_log_target ON admin_audit_log(target_type,target_id,created_at DESC);


-- Establish a one-time opening-balance baseline for accounts created before ledger coverage.
INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id,details)
SELECT a.user_id,'opening_balance',a.available_ton,a.locked_ton,
       'opening-balance:' || a.user_id::text,'account',a.user_id::text,
       jsonb_build_object('migration','ledger-reconciliation-baseline')
FROM wallet_accounts a
WHERE NOT EXISTS (SELECT 1 FROM wallet_ledger l WHERE l.user_id=a.user_id)
ON CONFLICT (idempotency_key) DO NOTHING;

INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
SELECT 'opening_balance',p.balance_ton,'platform-account','platform-opening-balance'
FROM wallet_platform_account p
WHERE p.id=1
  AND NOT EXISTS (SELECT 1 FROM wallet_platform_ledger)
ON CONFLICT (idempotency_key) DO NOTHING;


-- Independent approvals for high-value user withdrawals. A distinct second admin is required.
CREATE TABLE IF NOT EXISTS wallet_withdrawal_approvals (
    id BIGSERIAL PRIMARY KEY,
    withdrawal_id BIGINT NOT NULL REFERENCES wallet_withdrawals(id),
    admin_user_id BIGINT NOT NULL REFERENCES users(id),
    note TEXT NOT NULL DEFAULT '',
    tx_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(withdrawal_id, admin_user_id)
);
CREATE INDEX IF NOT EXISTS idx_withdrawal_approvals_withdrawal
    ON wallet_withdrawal_approvals(withdrawal_id, created_at);

ALTER TABLE wallet_withdrawal_approvals ADD COLUMN IF NOT EXISTS tx_hash TEXT;

               THEN lower(raw_transaction->>'hash')
             ELSE raw_transaction->>'hash'
           END AS canonical_hash
    FROM ton_transaction_inbox
    WHERE COALESCE(raw_transaction->>'hash', '') <> ''
), safe_candidates AS (
    SELECT c.*
    FROM candidates c
    WHERE NOT EXISTS (
        SELECT 1
        FROM ton_transaction_inbox other
        WHERE other.network=c.network
          AND other.account=c.account
          AND other.transaction_hash=c.canonical_hash
          AND other.id<>c.id
    )
)
UPDATE ton_transaction_inbox inbox
SET transaction_hash=safe.canonical_hash
FROM safe_candidates safe
WHERE inbox.id=safe.id
  AND inbox.transaction_hash IS DISTINCT FROM safe.canonical_hash;

-- Keep the durable scanner checkpoint aligned with the repaired inbox key.
UPDATE ton_transaction_checkpoints checkpoint
SET last_transaction_hash=inbox.transaction_hash
FROM ton_transaction_inbox inbox
WHERE checkpoint.network=inbox.network
  AND checkpoint.account=inbox.account
  AND checkpoint.last_lt=inbox.transaction_lt
  AND checkpoint.last_transaction_hash IS DISTINCT FROM inbox.transaction_hash;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS trace_snapshot JSONB,
    ADD COLUMN IF NOT EXISTS trace_finality JSONB,
    ADD COLUMN IF NOT EXISTS trace_is_finalized BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS trace_review_reason TEXT;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS nft_current_owner TEXT,
    ADD COLUMN IF NOT EXISTS nft_owner_verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS nft_owner_review_reason TEXT;


ALTER TABLE ton_transaction_inbox
    ADD COLUMN IF NOT EXISTS matched_deal_code VARCHAR(32),
    ADD COLUMN IF NOT EXISTS deal_match_status VARCHAR(24),
    ADD COLUMN IF NOT EXISTS deal_match_reason TEXT;
CREATE INDEX IF NOT EXISTS idx_ton_inbox_deal_match
    ON ton_transaction_inbox(network, account, deal_match_status, transaction_lt);

 
-- Short-lived, single-use TON Connect ownership challenges.
CREATE TABLE IF NOT EXISTS wallet_proof_challenges (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wallet_address TEXT,
    payload TEXT NOT NULL UNIQUE,
    domain TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_wallet_proof_challenges_active
    ON wallet_proof_challenges(user_id, wallet_address, expires_at)
    WHERE consumed_at IS NULL;

ALTER TABLE wallet_proof_challenges ALTER COLUMN wallet_address DROP NOT NULL;

 
-- Distinguish historically stored wallet addresses from cryptographically verified ownership.
ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_verified BOOLEAN NOT NULL DEFAULT FALSE;


-- Fast worker polling for queued NFT refunds.
CREATE INDEX IF NOT EXISTS idx_deals_refund_queue
    ON deals(updated_at)
    WHERE status='refund_requested';


-- Participant-visible dispute discussion. Evidence is append-only text for now;
-- binary attachments will use a separately configured private object store.
CREATE TABLE IF NOT EXISTS deal_dispute_messages (
    id BIGSERIAL PRIMARY KEY,
    dispute_id BIGINT NOT NULL REFERENCES deal_disputes(id),
    sender_id BIGINT NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_deal_dispute_messages_dispute_time
    ON deal_dispute_messages(dispute_id, created_at, id);


-- Append-only operator audit trail for privileged financial and dispute actions.
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id BIGSERIAL PRIMARY KEY,
    admin_user_id BIGINT NOT NULL REFERENCES users(id),
    action VARCHAR(64) NOT NULL,
    target_type VARCHAR(32) NOT NULL,
    target_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_log_time ON admin_audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_admin_audit_log_target ON admin_audit_log(target_type,target_id,created_at DESC);


-- Establish a one-time opening-balance baseline for accounts created before ledger coverage.
INSERT INTO wallet_ledger(user_id,entry_type,available_delta,locked_delta,idempotency_key,reference_type,reference_id,details)
SELECT a.user_id,'opening_balance',a.available_ton,a.locked_ton,
       'opening-balance:' || a.user_id::text,'account',a.user_id::text,
       jsonb_build_object('migration','ledger-reconciliation-baseline')
FROM wallet_accounts a
WHERE NOT EXISTS (SELECT 1 FROM wallet_ledger l WHERE l.user_id=a.user_id)
ON CONFLICT (idempotency_key) DO NOTHING;

INSERT INTO wallet_platform_ledger(entry_type,amount_ton,reference_id,idempotency_key)
SELECT 'opening_balance',p.balance_ton,'platform-account','platform-opening-balance'
FROM wallet_platform_account p
WHERE p.id=1
  AND NOT EXISTS (SELECT 1 FROM wallet_platform_ledger)
ON CONFLICT (idempotency_key) DO NOTHING;


-- Independent approvals for high-value user withdrawals. A distinct second admin is required.
CREATE TABLE IF NOT EXISTS wallet_withdrawal_approvals (
    id BIGSERIAL PRIMARY KEY,
    withdrawal_id BIGINT NOT NULL REFERENCES wallet_withdrawals(id),
    admin_user_id BIGINT NOT NULL REFERENCES users(id),
    note TEXT NOT NULL DEFAULT '',
    tx_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(withdrawal_id, admin_user_id)
);
CREATE INDEX IF NOT EXISTS idx_withdrawal_approvals_withdrawal
    ON wallet_withdrawal_approvals(withdrawal_id, created_at);

ALTER TABLE wallet_withdrawal_approvals ADD COLUMN IF NOT EXISTS tx_hash TEXT;
