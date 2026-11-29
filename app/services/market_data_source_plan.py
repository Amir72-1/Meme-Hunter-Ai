"""Offline provider-schema comparison and fee-aware source planning. PAPER_ONLY.

Does not execute trades, change paper_fee_bps / paper_slippage_bps, or invent
timestamp fields. Inventories only keys that exist on a supplied payload or in
Stage 10 / fixture evidence recorded in this module.
"""

from __future__ import annotations

from typing import Any

from app.config import Settings, get_settings
from app.services.freshness_pilot import DEX_TIMESTAMP_CANDIDATES, GECKO_TIMESTAMP_CANDIDATES, NOT_OBSERVATION_TIME_FIELDS
from app.services.paper_quote_service import PROVIDER_TS_KEYS

# Keys actually exercised by MHA fixtures / Stage 10 Dex pair objects.
# Stage 10 live token-pairs matches exposed identity + priceUsd + liquidity.usd
# and none of the parser candidate observation-time keys.
DEX_PAIR_STAGE10_PRESENT = (
    "chainId",
    "pairAddress",
    "baseToken",
    "quoteToken",
    "priceUsd",
    "liquidity",
)
DEX_PAIR_FIXTURE_KEYS = (
    "chainId",
    "dexId",
    "pairAddress",
    "baseToken",
    "quoteToken",
    "priceUsd",
    "marketCap",
    "fdv",
    "liquidity",
    "volume",
    "priceChange",
    "txns",
    "pairCreatedAt",
    "boosts",
)
# Paper-quote unit tests inject updatedAt; Stage 10 live token-pairs did not.
DEX_PARSER_CANDIDATES_NOT_OBSERVED_STAGE10 = DEX_TIMESTAMP_CANDIDATES

GECKO_TRADE_FIXTURE_KEYS = (
    "block_number",
    "tx_hash",
    "from_token_amount",
    "to_token_amount",
    "price_from_in_usd",
    "price_to_in_usd",
    "block_timestamp",
    "kind",
    "volume_in_usd",
    "from_token_address",
    "to_token_address",
    "is_anomalous",
)
GECKO_POOL_FIXTURE_KEYS = (
    "address",
    "name",
    "pool_created_at",
    "reserve_in_usd",
)

# Fee-like keys are listed only when a payload actually contains them.
FEE_LIKE_SUBSTRINGS = ("fee", "slippage", "priority", "tip", "gas", "rent")


def provider_endpoint_comparison() -> dict[str, Any]:
    return {
        "dexscreener_token_pairs": {
            "path": "/token-pairs/v1/solana/{mint}",
            "used_in_stage10": True,
            "pair_lock": "select pairAddress == tracked pool from a mint list",
            "authoritative_observation_timestamp": False,
            "evidence": (
                "Stage 10 live HTTP 200 pair documents had timestamp_fields_present=[]. "
                "Parser candidates updatedAt/priceTimestamp/lastTradeTimestamp/timestamp were absent. "
                "HTTP 200 and retrieval time are not freshness."
            ),
            "same_pair_object_as_pair_by_address": True,
        },
        "dexscreener_pair_by_address": {
            "path": "/pairs/v1/solana/{pairAddress}",
            "used_in_stage10": False,
            "pair_lock": "request exactly one tracked pool; reject any other pairAddress",
            "authoritative_observation_timestamp": False,
            "evidence": (
                "Documented pair object is the same schema as token-pairs. Offline fakes include "
                "pairCreatedAt (pool birth, not observation time) and do not include updatedAt "
                "unless a test injects it. Stage 12 live GET returned HTTP 404 for GATO's tracked "
                "PumpSwap pool; no pair document and no observation timestamp fields were present."
            ),
            "same_pair_object_as_token_pairs": True,
        },
        "geckoterminal_pool": {
            "path": "/networks/solana/pools/{pool}",
            "used_in_stage10": False,
            "authoritative_observation_timestamp": False,
            "liquidity_field": "reserve_in_usd",
            "evidence": (
                "inspect_pool_liquidity records pool_created_at as pool birth and sets "
                "observed_at=None, freshness_basis=RETRIEVAL_UNPROVEN, reject "
                "UNPROVEN_LIQUIDITY_FRESHNESS. Reserve USD is not executable depth."
            ),
        },
        "geckoterminal_trades": {
            "path": "/networks/solana/pools/{pool}/trades",
            "used_in_stage10": True,
            "authoritative_observation_timestamp": True,
            "timestamp_field": "attributes.block_timestamp",
            "meaning": "blockchain time of the latest returned trade, not quote retrieval time",
            "evidence": (
                "inspect_latest_pool_trade requires parseable block_timestamp, rejects future and "
                "age>paper_max_quote_age_seconds. Stage 10 live trades were STALE_TRADE or NO_TRADES. "
                "Trades do not carry pool liquidity."
            ),
        },
        "not_observation_time": list(NOT_OBSERVATION_TIME_FIELDS) + ["HTTP retrieval time", "market_snapshots.recorded_at"],
        "parser_candidates_dex": list(PROVIDER_TS_KEYS),
        "parser_candidates_gecko": list(GECKO_TIMESTAMP_CANDIDATES),
    }


def inventory_fee_like_fields(payload: Any) -> list[str]:
    """Return fee-like keys that actually exist. Does not interpret them as costs."""

    found: list[str] = []

    def walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                lowered = str(key).lower()
                if any(token in lowered for token in FEE_LIKE_SUBSTRINGS):
                    found.append(path)
                walk(value, path)
        elif isinstance(node, list):
            for index, item in enumerate(node[:8]):
                walk(item, f"{prefix}[{index}]")

    walk(payload, "")
    return list(dict.fromkeys(found))


def paper_cost_assumptions(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    return {
        "paper_fee_bps": settings.paper_fee_bps,
        "paper_slippage_bps": settings.paper_slippage_bps,
        "paper_max_slippage_bps": settings.paper_max_slippage_bps,
        "round_trip_hypothetical": (
            "historical_evaluation.round_trip_cost = 2 * ((fee_bps + slippage_bps) / 10000); "
            "paper fills use plan_fill: buy_price = observed * (1 + slippage_bps/10000), "
            "fee = fill_notional * fee_bps/10000. These remain in force until a separately "
            "reviewed change. They are not Dex or Gecko quotes."
        ),
        "pool_trading_fees": (
            "Not present on Stage 10 Dex pair observations or Gecko trade/pool fixtures used by MHA. "
            "PumpSwap sell-impact uses documented LP 20 bps + protocol 5 bps only when those values "
            "are supplied explicitly from on-chain mechanics — not from Dex/Gecko HTTP."
        ),
        "estimated_slippage": (
            "Paper slippage_bps is a configured haircut, not a provider depth curve. "
            "A cheaper or larger pool is not treated as safer."
        ),
        "network_transaction_fees": "Not supplied by DexScreener or GeckoTerminal pair/trade documents.",
        "priority_fees": "Not supplied by DexScreener or GeckoTerminal pair/trade documents.",
        "total_estimated_round_trip": (
            "Cannot be summed from current HTTP providers. Keep paper_fee_bps and "
            "paper_slippage_bps until a dedicated cost-model review."
        ),
        "execution_implemented": False,
    }
