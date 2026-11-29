# MEME HUNTER AI — Product vision

Status: direction for future stages. The current research dashboard, isolated stage evidence, and `PAPER_ONLY` controls stay in place. This document does not authorize live trading, wallet collection, deposits, custody, or signing.

MEME HUNTER AI is an autonomous trading agent. It is not a chatbot, a signal-selling platform, or a manual trading terminal.

## Customer experience

The customer should only need to:

1. Create an account.
2. Allocate trading capital.
3. Select a risk preference.
4. Activate the agent.
5. Monitor performance and withdraw available funds.

## Autonomous agent responsibilities

The agent must independently handle:

- Continuous market monitoring.
- Early memecoin discovery.
- Breaking news and viral narrative detection.
- Smart trader behavior analysis.
- Scam and manipulation detection.
- Opportunity evaluation.
- Entry and exit decisions.
- Position sizing.
- Profit-taking and loss management.
- Capital preservation.
- Trading cost optimization.
- Validated strategy improvements.
- Waiting when no suitable opportunity exists.

The agent must never force trades simply to remain active. Missing evidence stays unknown. A profitable-looking wallet, narrative, or score cannot override missing liquidity, security blockers, unverified identity, stale data, or missing critical evidence.

## Customer-facing interface

The final customer interface stays extremely simple:

- Home
- AI Agent
- Trading Activity
- Wallet
- Settings

The existing research dashboard remains the internal administrator interface. Do not replace it with the customer shell, and do not turn research pages into a conversation. Do not implement a conversational chatbot.

## Business objective

Seek sustainable positive returns after trading costs while managing downside risk.

Never guarantee profitability. Never fabricate performance, wallet histories, quotes, or strategy results. Historical profitability is not a future guarantee. Unknown costs and unknown outcomes stay unknown.

## Development restrictions

Continue Stage 45 under the existing `PAPER_ONLY` restrictions.

Do not introduce real-money trading, deposits, custody, wallet signing, or automatic execution yet. Real-money functionality requires successful strategy validation, security audits, explicit authorization, and regulatory review.

Stage 45, as already specified, is a paper-only public-wallet history research pilot. It is not copy-trading and it is not customer capital management. Dispatch still requires the operator to send `CONFIRM_STAGE45_WALLET_HISTORY_RESEARCH_PILOT` as the request. Mentioning that phrase here is not that authorization. The pilot must not spend leftover Stage 34 or Stage 43 requests, must not use private keys, and must not rewrite production scoring thresholds or the production catalog.

## How this guides later stages

Use this vision when choosing the next stage. Do not interrupt or redesign the current research infrastructure to imitate the final customer interface early.

- Keep administrator research routes, isolated stage databases, and read-only evidence separate from any future customer account surface.
- Build customer account, capital allocation, risk preference, activation, monitoring, and withdrawal only after paper strategy validation. Until then, show paper performance as paper performance.
- Teach the agent to wait. No suitable opportunity is a valid outcome.
- Treat smart-trader evidence as secondary research. It cannot force an entry or an exit.
- Count trading costs before claiming an improvement. Do not promote a strategy from one exceptional winning trade or from missing fees treated as zero.
- Leave automatic execution disabled until validation, security audit, explicit authorization, and regulatory review all exist.
