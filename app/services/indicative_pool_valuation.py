"""Indicative GATO/WSOL pool valuation from independent timestamps.

PAPER_ONLY. Decimal only. Never executable. Never fills PaperMarketQuote.liquidity_usd.
Does not invent live SOL/USD. Reserve-implied prices are not fills.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.config import Settings, get_settings
from app.services.geckoterminal_trades import PoolTradeObservation
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    STATUS_VERIFIED as RESERVES_VERIFIED,
    WSOL_MINT,
    OnChainLiquidityEvidence,
)
from app.services.sol_usd_evidence import STATUS_VERIFIED as SOL_VERIFIED, SolUsdObservation
from app.timeutil import as_utc, utc_now

STATUS_VERIFIED = "VERIFIED"
STATUS_REJECTED = "REJECTED"
# Reporting flag only. Not a paper trading or risk-score threshold.
DISCREPANCY_RELATIVE_FLAG = Decimal("0.10")
VALUATION_NOTE = (
    "Indicative reserve notional is not executable depth and is not simulated exit proceeds. "
    "Reserve-implied GATO/USD is not averaged with the trade price. "
    "SOL/USD is never inferred from GATO/USD."
)


@dataclass
class IndicativePoolValuation:
    status: str
    reject_reason: str | None
    executable: bool
    quote_side_usd: Decimal | None
    base_side_usd: Decimal | None
    combined_indicative_usd: Decimal | None
    reserve_implied_gato_sol: Decimal | None
    reserve_implied_gato_usd: Decimal | None
    trade_observed_gato_usd: Decimal | None
    sol_usd: Decimal | None
    abs_gato_usd_diff: Decimal | None
    rel_gato_usd_diff: Decimal | None
    discrepancy_flag: bool
    liquidity_usd: None
    base_ui_amount: Decimal | None
    quote_ui_amount: Decimal | None
    trade_observed_at: datetime | None
    reserve_observed_at: datetime | None
    sol_observed_at: datetime | None
    notes: str = VALUATION_NOTE
    details: dict[str, Any] = field(default_factory=dict)


def value_indicative_pool(
    *,
    reserves: OnChainLiquidityEvidence | None,
    trade: PoolTradeObservation | None,
    sol_usd: SolUsdObservation | None,
    settings: Settings | None = None,
    now: datetime | None = None,
    expected_pool: str = GATO_POOL,
    expected_base_mint: str = GATO_MINT,
    expected_quote_mint: str = WSOL_MINT,
) -> IndicativePoolValuation:
    """Compute indicative USD from verified reserves + independent prices. Not a fill."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    window = float(settings.paper_max_quote_age_seconds)
    result = IndicativePoolValuation(
        status=STATUS_REJECTED,
        reject_reason=None,
        executable=False,
        quote_side_usd=None,
        base_side_usd=None,
        combined_indicative_usd=None,
        reserve_implied_gato_sol=None,
        reserve_implied_gato_usd=None,
        trade_observed_gato_usd=None,
        sol_usd=None,
        abs_gato_usd_diff=None,
        rel_gato_usd_diff=None,
        discrepancy_flag=False,
        liquidity_usd=None,
        base_ui_amount=None,
        quote_ui_amount=None,
        trade_observed_at=None,
        reserve_observed_at=None,
        sol_observed_at=None,
        details={
            "would_connect_to_orders": False,
            "fills_paper_quote_liquidity_usd": False,
            "reserve_implied_is_executable": False,
            "prices_are_averaged": False,
            "window_seconds": window,
            "discrepancy_relative_flag": str(DISCREPANCY_RELATIVE_FLAG),
        },
    )

    if reserves is None or reserves.status != RESERVES_VERIFIED:
        result.reject_reason = (reserves.reject_reason if reserves else None) or "RESERVES_REJECTED"
        return _seal(result)
    if reserves.pool_address != expected_pool:
        result.reject_reason = "WRONG_POOL"
        return _seal(result)
    if reserves.base_mint != expected_base_mint or reserves.quote_mint != expected_quote_mint:
        result.reject_reason = "WRONG_TOKEN_MINT"
        return _seal(result)
    if reserves.base_ui_amount is None or reserves.quote_ui_amount is None:
        result.reject_reason = "MISSING_LIQUIDITY"
        return _seal(result)
    if reserves.base_ui_amount <= 0 or reserves.quote_ui_amount <= 0:
        result.reject_reason = "MISSING_LIQUIDITY"
        return _seal(result)
    reserve_at = as_utc(reserves.observed_at)
    result.reserve_observed_at = reserve_at
    result.base_ui_amount = reserves.base_ui_amount
    result.quote_ui_amount = reserves.quote_ui_amount
    if reserve_at is None:
        result.reject_reason = "MISSING_TIMESTAMP"
        return _seal(result)
    reserve_age = (now - reserve_at).total_seconds()
    result.details["reserve_age_seconds"] = reserve_age
    if reserve_age < 0:
        result.reject_reason = "FUTURE_SLOT_TIME"
        return _seal(result)
    if reserve_age > window:
        result.reject_reason = "STALE_SLOT_TIME"
        return _seal(result)

    if trade is None:
        result.reject_reason = "MISSING_TRADE"
        return _seal(result)
    if trade.pool_address != expected_pool or trade.token_mint != expected_base_mint:
        result.reject_reason = "WRONG_TOKEN_MINT" if trade.token_mint != expected_base_mint else "WRONG_POOL"
        return _seal(result)
    if trade.price_usd is None or trade.price_usd <= 0:
        result.reject_reason = "MISSING_PRICE"
        return _seal(result)
    trade_at = as_utc(trade.block_timestamp)
    result.trade_observed_at = trade_at
    result.trade_observed_gato_usd = trade.price_usd
    if trade_at is None:
        result.reject_reason = "MISSING_TIMESTAMP"
        return _seal(result)
    trade_age = (now - trade_at).total_seconds()
    result.details["trade_age_seconds"] = trade_age
    if trade_age < 0:
        result.reject_reason = "FUTURE_TIMESTAMP"
        return _seal(result)
    if trade_age > window:
        result.reject_reason = "STALE_TRADE"
        return _seal(result)

    if sol_usd is None or sol_usd.status != SOL_VERIFIED:
        result.reject_reason = (sol_usd.reject_reason if sol_usd else None) or "INDEPENDENT_SOL_USD"
        return _seal(result)
    if sol_usd.quote_mint != expected_quote_mint:
        result.reject_reason = "WRONG_MARKET"
        return _seal(result)
    if sol_usd.price_usd is None or sol_usd.price_usd <= 0:
        result.reject_reason = "INVALID_SOL_USD"
        return _seal(result)
    sol_at = as_utc(sol_usd.observed_at)
    result.sol_observed_at = sol_at
    result.sol_usd = sol_usd.price_usd
    if sol_at is None:
        result.reject_reason = "MISSING_TIMESTAMP"
        return _seal(result)
    sol_age = (now - sol_at).total_seconds()
    result.details["sol_usd_age_seconds"] = sol_age
    if sol_age < 0:
        result.reject_reason = "FUTURE_TIMESTAMP"
        return _seal(result)
    if sol_age > window:
        result.reject_reason = "STALE_SOL_USD"
        return _seal(result)

    quote_side = reserves.quote_ui_amount * sol_usd.price_usd
    base_side = reserves.base_ui_amount * trade.price_usd
    combined = quote_side + base_side
    implied_sol = reserves.quote_ui_amount / reserves.base_ui_amount
    implied_usd = implied_sol * sol_usd.price_usd
    abs_diff = abs(implied_usd - trade.price_usd)
    rel_diff = abs_diff / trade.price_usd
    flagged = rel_diff >= DISCREPANCY_RELATIVE_FLAG

    result.quote_side_usd = quote_side
    result.base_side_usd = base_side
    result.combined_indicative_usd = combined
    result.reserve_implied_gato_sol = implied_sol
    result.reserve_implied_gato_usd = implied_usd
    result.abs_gato_usd_diff = abs_diff
    result.rel_gato_usd_diff = rel_diff
    result.discrepancy_flag = flagged
    result.status = STATUS_VERIFIED
    result.reject_reason = None
    result.details["sol_usd_provider"] = sol_usd.provider
    result.details["sol_usd_market_id"] = sol_usd.market_id
    result.details["sol_usd_is_mock"] = sol_usd.provider.startswith("mock_")
    result.details["discrepancy_flagged"] = flagged
    if flagged:
        result.notes = (
            f"{VALUATION_NOTE} GATO/USD trade and reserve-implied GATO/USD differ by "
            f"{rel_diff:.2%}; values are reported separately and are not averaged."
        )
    return _seal(result)


def _seal(result: IndicativePoolValuation) -> IndicativePoolValuation:
    result.executable = False
    result.liquidity_usd = None
    result.details["executable_quote"] = False
    result.details["would_connect_to_orders"] = False
    result.details["fills_paper_quote_liquidity_usd"] = False
    return result
