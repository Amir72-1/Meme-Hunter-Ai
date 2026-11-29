"""Hypothetical PumpSwap SELL impact. PAPER_ONLY. Never a fill or order.

PumpSwap is a constant-product AMM. Sells use effective quote reserves
(vault + virtual_quote_reserves). Fees are taken from gross quote out:
ceil(gross * lp_bps / 10000) + protocol + creator. Paper fee/slippage is
not applied on top.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from typing import Any

from app.config import Settings, get_settings
from app.services.paper_money import ZERO, money, quantity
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
MECHANICS = "pumpswap_constant_product_sell_exact_base_in"
DOCUMENTED_LP_FEE_BPS = 20
DOCUMENTED_PROTOCOL_FEE_BPS = 5
BPS = Decimal("10000")
IMPACT_NOTE = (
    "Hypothetical PumpSwap sell. Estimated WSOL is not a guaranteed fill. "
    "virtual_quote_reserves and creator fee must be supplied explicitly. "
    "Paper BUY fee/slippage is not applied again."
)


@dataclass
class HypotheticalSellImpact:
    status: str
    reject_reason: str | None
    executable: bool
    mechanics: str
    sell_ui_amount: Decimal | None
    sell_raw_amount: int | None
    gross_wsol_raw: int | None
    net_wsol_raw: int | None
    net_wsol_ui: Decimal | None
    lp_fee_raw: int | None
    protocol_fee_raw: int | None
    creator_fee_raw: int | None
    estimated_usd_proceeds: Decimal | None
    estimated_price_impact: Decimal | None
    estimated_realized_pnl_usd: Decimal | None
    cost_basis_used_usd: Decimal | None
    assumptions: dict[str, Any] = field(default_factory=dict)
    uncertainty_flags: list[str] = field(default_factory=list)
    notes: str = IMPACT_NOTE
    details: dict[str, Any] = field(default_factory=dict)


def estimate_pumpswap_sell(
    *,
    reserves: OnChainLiquidityEvidence | None,
    sol_usd: SolUsdObservation | None,
    sell_ui_amount: Decimal | None,
    cost_basis_usd: Decimal | None,
    position_ui_amount: Decimal | None,
    lp_fee_bps: int,
    protocol_fee_bps: int,
    creator_fee_bps: int,
    virtual_quote_reserves: int,
    settings: Settings | None = None,
    now: datetime | None = None,
    expected_pool: str = GATO_POOL,
    expected_base_mint: str = GATO_MINT,
    expected_quote_mint: str = WSOL_MINT,
    trade_observed_at: datetime | None = None,
) -> HypotheticalSellImpact:
    """Conservative exact-base-in sell quote. Does not place orders or write quotes."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    window = float(settings.paper_max_quote_age_seconds)
    result = HypotheticalSellImpact(
        status=STATUS_REJECTED,
        reject_reason=None,
        executable=False,
        mechanics=MECHANICS,
        sell_ui_amount=None,
        sell_raw_amount=None,
        gross_wsol_raw=None,
        net_wsol_raw=None,
        net_wsol_ui=None,
        lp_fee_raw=None,
        protocol_fee_raw=None,
        creator_fee_raw=None,
        estimated_usd_proceeds=None,
        estimated_price_impact=None,
        estimated_realized_pnl_usd=None,
        cost_basis_used_usd=None,
        assumptions={
            "mechanics": MECHANICS,
            "lp_fee_bps": lp_fee_bps,
            "protocol_fee_bps": protocol_fee_bps,
            "creator_fee_bps": creator_fee_bps,
            "virtual_quote_reserves": virtual_quote_reserves,
            "paper_fee_applied": False,
            "paper_slippage_applied": False,
            "prices_averaged": False,
            "guaranteed_fill": False,
        },
        details={"would_connect_to_orders": False, "fills_paper_quote": False, "window_seconds": window},
    )
    flags: list[str] = []
    if lp_fee_bps != DOCUMENTED_LP_FEE_BPS or protocol_fee_bps != DOCUMENTED_PROTOCOL_FEE_BPS:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        result.notes = f"{IMPACT_NOTE} Documented PumpSwap LP/protocol fees are 20/5 bps."
        return _seal(result, flags)
    if lp_fee_bps < 0 or protocol_fee_bps < 0 or creator_fee_bps < 0:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        return _seal(result, flags)
    if creator_fee_bps + lp_fee_bps + protocol_fee_bps >= 10000:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        return _seal(result, flags)

    if reserves is None or reserves.status != RESERVES_VERIFIED:
        result.reject_reason = (reserves.reject_reason if reserves else None) or "RESERVES_REJECTED"
        return _seal(result, flags)
    if reserves.pool_address != expected_pool:
        result.reject_reason = "WRONG_POOL"
        return _seal(result, flags)
    if reserves.base_mint != expected_base_mint or reserves.quote_mint != expected_quote_mint:
        result.reject_reason = "WRONG_TOKEN_MINT"
        return _seal(result, flags)
    if reserves.details.get("base_token_standard") == "token-2022":
        flags.append("TOKEN_2022_BASE_NO_TRANSFER_FEE_ASSUMED")
    if reserves.base_amount_raw is None or reserves.quote_amount_raw is None:
        result.reject_reason = "MISSING_LIQUIDITY"
        return _seal(result, flags)
    if reserves.base_amount_raw <= 0 or reserves.quote_amount_raw <= 0:
        result.reject_reason = "INSUFFICIENT_RESERVES"
        return _seal(result, flags)
    if reserves.base_decimals is None or reserves.quote_decimals is None:
        result.reject_reason = "INVALID_TOKEN_DECIMALS"
        return _seal(result, flags)
    reserve_at = as_utc(reserves.observed_at)
    if reserve_at is None:
        result.reject_reason = "MISSING_TIMESTAMP"
        return _seal(result, flags)
    reserve_age = (now - reserve_at).total_seconds()
    if reserve_age < 0 or reserve_age > window:
        result.reject_reason = "STALE_SLOT_TIME" if reserve_age > window else "FUTURE_SLOT_TIME"
        return _seal(result, flags)
    if trade_observed_at is not None:
        trade_at = as_utc(trade_observed_at)
        if trade_at is None:
            result.reject_reason = "MISSING_TIMESTAMP"
            return _seal(result, flags)
        if abs((trade_at - reserve_at).total_seconds()) > window:
            result.reject_reason = "MISMATCHED_OBSERVATION_TIMES"
            return _seal(result, flags)

    if sol_usd is None or sol_usd.status != SOL_VERIFIED:
        result.reject_reason = (sol_usd.reject_reason if sol_usd else None) or "INDEPENDENT_SOL_USD"
        return _seal(result, flags)
    if sol_usd.quote_mint != expected_quote_mint:
        result.reject_reason = "WRONG_MARKET"
        return _seal(result, flags)
    if sol_usd.price_usd is None or sol_usd.price_usd <= 0:
        result.reject_reason = "INVALID_SOL_USD"
        return _seal(result, flags)
    sol_at = as_utc(sol_usd.observed_at)
    if sol_at is None:
        result.reject_reason = "MISSING_TIMESTAMP"
        return _seal(result, flags)
    sol_age = (now - sol_at).total_seconds()
    if sol_age < 0 or sol_age > window:
        result.reject_reason = "STALE_SOL_USD" if sol_age > window else "FUTURE_TIMESTAMP"
        return _seal(result, flags)
    if abs((sol_at - reserve_at).total_seconds()) > window:
        result.reject_reason = "MISMATCHED_OBSERVATION_TIMES"
        return _seal(result, flags)

    if sell_ui_amount is None or sell_ui_amount <= ZERO:
        result.reject_reason = "INVALID_SIZE"
        return _seal(result, flags)
    sell_ui = quantity(sell_ui_amount)
    if position_ui_amount is not None and sell_ui > quantity(position_ui_amount):
        result.reject_reason = "INSUFFICIENT_HOLDINGS"
        return _seal(result, flags)
    scale = 10 ** int(reserves.base_decimals)
    sell_raw = int((sell_ui * Decimal(scale)).to_integral_value(rounding=ROUND_DOWN))
    if sell_raw <= 0:
        result.reject_reason = "INVALID_SIZE"
        result.notes = f"{IMPACT_NOTE} UI quantity is smaller than one on-chain atom."
        return _seal(result, flags)
    base_raw = int(reserves.base_amount_raw)
    quote_raw = int(reserves.quote_amount_raw)
    if virtual_quote_reserves < 0:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        flags.append("NEGATIVE_VIRTUAL_QUOTE_RESERVES")
        return _seal(result, flags)
    effective_quote = quote_raw + int(virtual_quote_reserves)
    if effective_quote <= 0:
        result.reject_reason = "INSUFFICIENT_RESERVES"
        return _seal(result, flags)
    if virtual_quote_reserves == 0:
        flags.append("VIRTUAL_QUOTE_RESERVES_EXPLICITLY_ZERO")
    if creator_fee_bps == 0:
        flags.append("CREATOR_FEE_EXPLICITLY_ZERO")

    gross = (effective_quote * sell_raw) // (base_raw + sell_raw)
    if gross <= 0:
        result.reject_reason = "INSUFFICIENT_RESERVES"
        return _seal(result, flags)
    lp_fee = _ceil_bps(gross, lp_fee_bps)
    protocol_fee = _ceil_bps(gross, protocol_fee_bps)
    creator_fee = _ceil_bps(gross, creator_fee_bps)
    total_fee = lp_fee + protocol_fee + creator_fee
    if total_fee >= gross:
        result.reject_reason = "INSUFFICIENT_RESERVES"
        return _seal(result, flags)
    # LP fee stays in the pool; user outflow cannot exceed the real quote vault.
    vault_outflow = gross - lp_fee
    if vault_outflow > quote_raw:
        result.reject_reason = "INSUFFICIENT_RESERVES"
        flags.append("EFFECTIVE_QUOTE_EXCEEDS_VAULT")
        return _seal(result, flags)
    net = gross - total_fee
    quote_scale = Decimal(10 ** int(reserves.quote_decimals))
    net_ui = Decimal(net) / quote_scale
    proceeds = money(net_ui * sol_usd.price_usd)
    mid_before = Decimal(effective_quote) / Decimal(base_raw)
    mid_after = Decimal(effective_quote - vault_outflow) / Decimal(base_raw + sell_raw)
    impact = (mid_before - mid_after) / mid_before if mid_before > 0 else None
    allocated_cost = None
    pnl = None
    if cost_basis_usd is not None and position_ui_amount is not None and quantity(position_ui_amount) > ZERO:
        allocated_cost = money(money(cost_basis_usd) * sell_ui / quantity(position_ui_amount))
        pnl = money(proceeds - allocated_cost)

    result.status = STATUS_VERIFIED
    result.reject_reason = None
    result.sell_ui_amount = sell_ui
    result.sell_raw_amount = sell_raw
    result.gross_wsol_raw = gross
    result.net_wsol_raw = net
    result.net_wsol_ui = net_ui
    result.lp_fee_raw = lp_fee
    result.protocol_fee_raw = protocol_fee
    result.creator_fee_raw = creator_fee
    result.estimated_usd_proceeds = proceeds
    result.estimated_price_impact = impact
    result.estimated_realized_pnl_usd = pnl
    result.cost_basis_used_usd = allocated_cost
    result.details.update(
        {
            "base_reserve_raw": base_raw,
            "quote_reserve_raw": quote_raw,
            "effective_quote_raw": effective_quote,
            "sol_usd": str(sol_usd.price_usd),
            "sol_usd_provider": sol_usd.provider,
            "mid_wsol_per_gato_before": str(mid_before),
            "mid_wsol_per_gato_after": str(mid_after),
            "paper_qty_converted_with_decimals": int(reserves.base_decimals),
        }
    )
    return _seal(result, flags)


def _ceil_bps(amount: int, bps: int) -> int:
    if bps == 0:
        return 0
    return (amount * bps + 9999) // 10000


def _seal(result: HypotheticalSellImpact, flags: list[str]) -> HypotheticalSellImpact:
    result.executable = False
    result.uncertainty_flags = list(flags)
    result.details["executable_quote"] = False
    result.details["would_connect_to_orders"] = False
    result.details["guaranteed_fill"] = False
    result.details["uncertainty_flags"] = list(flags)
    return result
