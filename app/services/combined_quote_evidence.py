"""Combine GeckoTerminal trade price with PumpSwap slot-stamped reserves.

PAPER_ONLY. Stored/mocked evaluation only. This module never writes the
production catalog, never marks a quote executable, and never places orders.
HTTP retrieval time is never an observation timestamp.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.config import Settings, get_settings
from app.services.geckoterminal_trades import PoolTradeObservation
from app.services.indicative_pool_valuation import value_indicative_pool
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    SLOT_TIME_CLOCK_SKEW_SECONDS,
    STATUS_VERIFIED,
    WSOL_MINT,
    OnChainLiquidityEvidence,
)
from app.services.sol_usd_evidence import SolUsdObservation
from app.timeutil import as_utc, utc_now

PRICE_SOURCE = "geckoterminal_pool_trades"
LIQUIDITY_SOURCE = "solana_rpc_pumpswap_vaults"
COMBINED_SOURCE = "gecko_trade_plus_pumpswap_reserves"
STATUS_REJECTED = "REJECTED"
MILESTONE_BLOCKS_EXECUTION = True

VALUATION_NOTE = (
    "GATO/USD from a pool trade does not supply independently sourced SOL/USD. "
    "Vault balances are reserve quantities at one slot, not executable depth. "
    "A recent trade does not prove a fill. Indicative reserve notional is not "
    "simulated exit proceeds."
)


@dataclass
class CombinedQuoteEvidence:
    status: str
    reject_reason: str | None
    executable: bool
    expected_pool: str
    expected_base_mint: str
    expected_quote_mint: str
    pair_match: bool
    mint_match: bool
    price_usd: Decimal | None
    liquidity_usd: Decimal | None
    indicative_reserve_usd: Decimal | None
    price_source: str = PRICE_SOURCE
    liquidity_source: str = LIQUIDITY_SOURCE
    evidence_source: str = COMBINED_SOURCE
    tx_signature: str | None = None
    trade_block_number: int | None = None
    trade_observed_at: datetime | None = None
    price_freshness_basis: str = FRESHNESS_UNPROVEN
    reserve_snapshot_slot: int | None = None
    reserve_block_time: int | None = None
    reserve_observed_at: datetime | None = None
    liquidity_freshness_basis: str = FRESHNESS_UNPROVEN
    base_amount_raw: Decimal | None = None
    quote_amount_raw: Decimal | None = None
    base_ui_amount: Decimal | None = None
    quote_ui_amount: Decimal | None = None
    base_decimals: int | None = None
    quote_decimals: int | None = None
    base_mint: str | None = None
    quote_mint: str | None = None
    missing_for_fill_model: list[str] = field(default_factory=list)
    notes: str = VALUATION_NOTE
    details: dict[str, Any] = field(default_factory=dict)


def evaluate_combined_quote_evidence(
    trade: PoolTradeObservation | None,
    liquidity: OnChainLiquidityEvidence | None,
    *,
    expected_pool: str = GATO_POOL,
    expected_base_mint: str = GATO_MINT,
    expected_quote_mint: str = WSOL_MINT,
    settings: Settings | None = None,
    now: datetime | None = None,
    quote_mint_usd: Decimal | None = None,
    quote_mint_usd_observed_at: datetime | None = None,
    sol_usd: SolUsdObservation | None = None,
) -> CombinedQuoteEvidence:
    """Validate matched pool evidence. Never returns executable=True in this milestone."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    window = float(settings.paper_max_quote_age_seconds)
    evidence = CombinedQuoteEvidence(
        status=STATUS_REJECTED,
        reject_reason=None,
        executable=False,
        expected_pool=expected_pool,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        pair_match=False,
        mint_match=False,
        price_usd=None,
        liquidity_usd=None,
        indicative_reserve_usd=None,
        details={
            "milestone_blocks_execution": MILESTONE_BLOCKS_EXECUTION,
            "http_retrieval_is_not_observation_time": True,
            "on_chain_block_time_is_not_last_write": True,
            "liquidity_is_executable_depth": False,
            "recent_trade_does_not_guarantee_fill": True,
            "indicative_reserve_is_not_exit_proceeds": True,
            "would_connect_to_orders": False,
            "price_freshness_seconds": window,
            "liquidity_freshness_seconds": window,
        },
    )
    missing = [
        "INDEPENDENT_SOL_USD",
        "SOL_USD_PROVIDER_TIMESTAMP",
        "EXECUTABLE_DEPTH_MODEL",
        "SIMULATED_EXIT_PROCEEDS",
    ]

    if trade is None:
        evidence.reject_reason = "MISSING_TRADE"
        evidence.missing_for_fill_model = missing
        evidence.notes = f"{VALUATION_NOTE} Trade evidence is missing."
        return _seal(evidence)

    evidence.tx_signature = trade.tx_hash
    evidence.trade_block_number = trade.block_number
    evidence.trade_observed_at = as_utc(trade.block_timestamp)
    evidence.price_usd = trade.price_usd
    evidence.price_freshness_basis = FRESHNESS_PROVIDER
    evidence.details["trade_retrieved_at"] = trade.retrieved_at.isoformat() if trade.retrieved_at else None
    evidence.details["trade_kind"] = trade.kind
    evidence.details["from_token_address"] = trade.from_token_address
    evidence.details["to_token_address"] = trade.to_token_address

    if liquidity is None:
        evidence.reject_reason = "MISSING_RESERVES"
        evidence.missing_for_fill_model = missing
        evidence.notes = f"{VALUATION_NOTE} Reserve evidence is missing."
        return _seal(evidence)

    evidence.reserve_snapshot_slot = liquidity.context_slot
    evidence.reserve_block_time = liquidity.block_time
    evidence.reserve_observed_at = as_utc(liquidity.observed_at)
    evidence.liquidity_freshness_basis = liquidity.freshness_basis
    evidence.base_amount_raw = liquidity.base_amount_raw
    evidence.quote_amount_raw = liquidity.quote_amount_raw
    evidence.base_ui_amount = liquidity.base_ui_amount
    evidence.quote_ui_amount = liquidity.quote_ui_amount
    evidence.base_decimals = liquidity.base_decimals
    evidence.quote_decimals = liquidity.quote_decimals
    evidence.base_mint = liquidity.base_mint
    evidence.quote_mint = liquidity.quote_mint
    evidence.details["rpc_retrieved_at"] = (
        liquidity.retrieved_at.isoformat() if liquidity.retrieved_at else None
    )
    evidence.details["liquidity_reject_reason"] = liquidity.reject_reason

    if trade.pool_address != expected_pool or liquidity.pool_address != expected_pool:
        evidence.reject_reason = "WRONG_POOL"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    evidence.pair_match = True

    if trade.token_mint != expected_base_mint:
        evidence.reject_reason = "WRONG_TOKEN_MINT"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if liquidity.status != STATUS_VERIFIED:
        evidence.reject_reason = liquidity.reject_reason or "RESERVES_REJECTED"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if liquidity.base_mint != expected_base_mint or liquidity.quote_mint != expected_quote_mint:
        evidence.reject_reason = "WRONG_TOKEN_MINT"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    evidence.mint_match = True

    mapping_reason = _price_mapping_reason(trade, expected_base_mint, expected_quote_mint)
    if mapping_reason:
        evidence.reject_reason = mapping_reason
        evidence.missing_for_fill_model = missing
        return _seal(evidence)

    if evidence.trade_observed_at is None:
        evidence.reject_reason = "MISSING_TIMESTAMP"
        evidence.price_freshness_basis = FRESHNESS_UNPROVEN
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    trade_age = (now - evidence.trade_observed_at).total_seconds()
    evidence.details["trade_age_seconds"] = trade_age
    if trade_age < 0:
        evidence.reject_reason = "FUTURE_TIMESTAMP"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if trade_age > window:
        evidence.reject_reason = "STALE_TRADE"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)

    if liquidity.context_slot is None:
        evidence.reject_reason = "MISSING_CONTEXT_SLOT"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if liquidity.freshness_basis != FRESHNESS_PROVIDER or evidence.reserve_observed_at is None:
        evidence.reject_reason = liquidity.reject_reason or "MISSING_BLOCK_TIME"
        evidence.liquidity_freshness_basis = FRESHNESS_UNPROVEN
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    reserve_age = (now - evidence.reserve_observed_at).total_seconds()
    evidence.details["reserve_age_seconds"] = reserve_age
    if reserve_age < -float(SLOT_TIME_CLOCK_SKEW_SECONDS):
        evidence.reject_reason = "FUTURE_SLOT_TIME"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if reserve_age > window:
        evidence.reject_reason = "STALE_SLOT_TIME"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if liquidity.base_ui_amount is None or liquidity.quote_ui_amount is None:
        evidence.reject_reason = "MISSING_LIQUIDITY"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)
    if liquidity.base_ui_amount <= 0 or liquidity.quote_ui_amount <= 0:
        evidence.reject_reason = "MISSING_LIQUIDITY"
        evidence.missing_for_fill_model = missing
        return _seal(evidence)

    missing = ["EXECUTABLE_DEPTH_MODEL", "SIMULATED_EXIT_PROCEEDS"]
    evidence.liquidity_usd = None
    evidence.indicative_reserve_usd = None
    evidence.details["sol_usd_used"] = False
    if sol_usd is None and quote_mint_usd is not None:
        from app.services.sol_usd_evidence import MOCK_SOL_USD_PROVIDER, SOL_USD_MARKET_ID, STATUS_VERIFIED as SOL_OK

        wrapped = SolUsdObservation(
            provider=MOCK_SOL_USD_PROVIDER,
            quote_mint=expected_quote_mint,
            market_id=SOL_USD_MARKET_ID,
            price_usd=quote_mint_usd,
            observed_at=as_utc(quote_mint_usd_observed_at),
            retrieved_at=now,
            freshness_basis=FRESHNESS_PROVIDER if quote_mint_usd_observed_at else FRESHNESS_UNPROVEN,
            status=SOL_OK if quote_mint_usd_observed_at else "REJECTED",
            reject_reason=None if quote_mint_usd_observed_at else "SOL_USD_PROVIDER_TIMESTAMP",
        )
        sol_usd = wrapped
    if sol_usd is not None:
        valuation = value_indicative_pool(
            reserves=liquidity,
            trade=trade,
            sol_usd=sol_usd,
            settings=settings,
            now=now,
            expected_pool=expected_pool,
            expected_base_mint=expected_base_mint,
            expected_quote_mint=expected_quote_mint,
        )
        evidence.details["indicative_valuation"] = {
            "status": valuation.status,
            "reject_reason": valuation.reject_reason,
            "quote_side_usd": str(valuation.quote_side_usd) if valuation.quote_side_usd is not None else None,
            "base_side_usd": str(valuation.base_side_usd) if valuation.base_side_usd is not None else None,
            "combined_indicative_usd": (
                str(valuation.combined_indicative_usd) if valuation.combined_indicative_usd is not None else None
            ),
            "reserve_implied_gato_usd": (
                str(valuation.reserve_implied_gato_usd) if valuation.reserve_implied_gato_usd is not None else None
            ),
            "discrepancy_flag": valuation.discrepancy_flag,
            "executable": False,
        }
        evidence.details["sol_usd_used"] = valuation.status == "VERIFIED"
        if valuation.status == "VERIFIED":
            evidence.indicative_reserve_usd = valuation.combined_indicative_usd
        else:
            missing = [valuation.reject_reason or "INDEPENDENT_SOL_USD", *missing]
    else:
        missing = ["INDEPENDENT_SOL_USD", "SOL_USD_PROVIDER_TIMESTAMP", *missing]

    evidence.missing_for_fill_model = missing
    evidence.status = STATUS_VERIFIED
    evidence.reject_reason = None
    evidence.executable = False
    evidence.notes = (
        f"{VALUATION_NOTE} Combined pool evidence is internally consistent. "
        "This milestone does not promote an executable paper quote."
    )
    return _seal(evidence)


def _price_mapping_reason(
    trade: PoolTradeObservation,
    expected_base_mint: str,
    expected_quote_mint: str,
) -> str | None:
    from_addr = trade.from_token_address
    to_addr = trade.to_token_address
    if from_addr == expected_base_mint and to_addr == expected_base_mint:
        return "AMBIGUOUS_TOKEN_PRICE"
    if from_addr is None or to_addr is None:
        return "AMBIGUOUS_TOKEN_PRICE"
    sides = {from_addr, to_addr}
    if expected_base_mint not in sides:
        return "WRONG_TOKEN_MINT"
    if expected_quote_mint not in sides:
        return "WRONG_QUOTE_MINT"
    return None


def _seal(evidence: CombinedQuoteEvidence) -> CombinedQuoteEvidence:
    evidence.executable = False
    evidence.details["executable_quote"] = False
    evidence.details["would_connect_to_orders"] = False
    evidence.details["missing_for_fill_model"] = list(evidence.missing_for_fill_model)
    return evidence
