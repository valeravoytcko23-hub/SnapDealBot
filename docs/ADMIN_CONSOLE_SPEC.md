# SnapDeal Admin Console and Product Rules

## Purpose

Provide a separate, authenticated operations workspace at `/admin`. The console is distinct from the customer Mini App and must enforce authorization on the server for every request. Hiding UI controls is not authorization.

## Navigation

1. **Overview** — gross deal volume, platform fees, completed/active deals, active users, wallet liabilities, open disputes, pending deposits/withdrawals, payouts awaiting reconciliation, worker health and recent incidents.
2. **Users** — searchable/paginated directory; user detail with Telegram identity, wallet addresses, account status, VIP tier, referral data, deal history, disputes, wallet balances and immutable ledger history, admin notes and audit timeline.
3. **Deals** — searchable deal list and detail with parties, terms, NFT/collection data, fee calculation, state transitions, escrow events and transaction links.
4. **Disputes** — open queue, evidence and conversation history, frozen-funds state, resolution decision, reason and outcome history.
5. **Wallets & finance** — account balances, immutable ledger, deposit intents/reviews, withdrawals, payout queue, chain payout reconciliation and refunds.
6. **Broadcasts** — draft, audience filters, preview, explicit send confirmation, batch/rate-limited delivery, progress, failure/retry visibility and send history. Do not expose bot credentials or permit arbitrary code execution.
7. **PRO / VIP** — tier definitions, entitlements, discounts, subscription lifecycle and audited manual grants/revocations.
8. **Referrals** — referral attribution, invited users, rewards, conversion and ledger-linked reward history.
9. **NFT & risk** — collection/ownership checks, suspicious activity signals, stale provider data and review queue. Risk scores are advisory, not proof.
10. **System & audit** — API/database/provider health, worker heartbeats/lag, failed jobs, operational settings, admin roles/permissions and immutable admin action log.

## User management capabilities

- Search by Telegram ID, username and wallet address; paginate and filter by status, VIP tier and activity.
- Open a user profile with linked deals, disputes, wallet history and referrals.
- Suspend/restore platform access with a mandatory reason and audit record.
- Manage VIP entitlements with expiry and audit history.
- Add internal notes visible only to authorized admins.
- Never edit or delete immutable ledger rows or rewrite historical transactions.
- Any balance correction must be a dedicated compensating ledger entry with reason, actor, reference and idempotency key.

## Financial and deal rules

- Deal completion automatically starts seller settlement after the agreed conditions have been confirmed by the platform's verified state machine.
- Opening a dispute freezes the deal's funds and prevents payout/refund transitions until an authorized resolution.
- A refund may be authorized by an administrator, or automatically only after both buyer and seller have independently confirmed consent for the exact deal and refund terms. Consent must be authenticated, timestamped, persisted and revocable only before execution is claimed.
- Every chain side effect must be idempotent and reconcilable. An ambiguous broadcast result must go to manual review; never blindly retry.
- All admin financial actions require server-side permission checks, confirmation, reason and immutable audit events.
- Keep mainnet custody and automated payout switches disabled until testnet, security and reconciliation gates pass.

## Commission policy

- For deals with price **at or below 300 TON**, platform commission is **5%**, with a **minimum fee of 0.5 TON**.
- For deals with price **strictly greater than 300 TON**, platform commission is **7%**. The 0.5 TON minimum applies only to the at-or-below-300 TON tier.
- Boundary behavior: a 300 TON deal uses 5% (15 TON fee); a deal above 300 TON uses 7%.
- Fee calculation is server-authoritative, deterministic, stored on the deal at creation, visible to both parties before confirmation, and covered by boundary tests.
- Existing VIP discounts are currently applied after the tier fee is calculated. This behavior is preserved for now; whether VIP discounts should continue to reduce the new 7% tier should be reviewed before production rollout.
- Gas reserve is a separate line item and must not be presented as platform commission.

## Security and operations requirements

- Separate admin page and navigation; no admin access from client-side flags alone.
- Reuse Telegram init-data verification, then enforce admin identity and role permissions on every admin endpoint.
- Add least-privilege roles (for example: read-only analyst, support, finance operator, superadmin).
- Sensitive operations require step-up confirmation, reason codes and immutable audit events.
- Broadcasts require audience preview, test send and explicit confirmation; process in bounded batches with rate limits.
- Add pagination, filters, bounded query sizes and safe output encoding.
- Never expose seed phrases, private keys, bot tokens, database URLs or secret environment values in the console.
- Add tests for unauthorized access, role boundaries, double execution, dispute freezes, mutual refund consent, commission boundaries and broadcast audience selection.

## Delivery sequence

1. Finish financial state-machine and TON verification risks before enabling automated settlement.
2. Implement commission rules after the missing fixed fee value and VIP interaction are confirmed.
3. Add admin data APIs, role model and audit schema.
4. Build the separate responsive admin page against those APIs.
5. Add user management and support workflows.
6. Add broadcast queue and delivery logs.
7. Add operational dashboards, alerts and testnet end-to-end coverage.
8. Keep the pull request in draft until CI and financial tests are verified. Do not deploy or merge without explicit approval.


## Implementation note

The initial separate `/admin` surface currently provides a protected operational overview, user/deal search, finance queues, disputes, and audit-log viewing. The full role model and advanced write workflows listed above remain staged work, not claimed as complete.
