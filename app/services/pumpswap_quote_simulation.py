"""Fee-aware PumpSwap quote simulation on mocked verified state. PAPER_ONLY.

Does not place orders, write quotes, or change paper_fee_bps / paper_slippage_bps.
Unknown fee classes stay UNKNOWN and are not invented as zero.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from typing import Any

from app.config import Settings, get_settings
from app.services.onchain_observation import STATUS_VERIFIED, VerifiedOnChainObservation
from app.services.paper_money import ZERO, money
from app.services.pumpswap_sell_impact import (
    DOCUMENTED_LP_FEE_BPS,
    DOCUMENTED_PROTOCOL_FEE_BPS,
    MECHANICS,
    _ceil_bps,
)
from app.timeutil import as_utc, utc_now

STATUS_REJECTED = "REJECTED"
STATUS_ESTIMATED = "ESTIMATED"
UNKNOWN = "UNKNOWN"
BUY_MECHANICS = "pumpswap_constant_product_buy_exact_quote_in"
BUY_FEE_APPLICATION = "fees_on_quote_in_gross_same_documented_lp_protocol_bps"


@dataclass
class FeeAwareQuoteSimulation:
    status: str
    reject_reason: str | None
    executable_quote: bool
    pool_trading_fees: dict[str, Any]
    price_impact: dict[str, Any]
    slippage_allowance: dict[str, Any]
    network_fee: str
    priority_fee: str
    total_entry_cost: dict[str, Any]
    total_exit_cost: dict[str, Any]
    round_trip_break_even: dict[str, Any]
    buy_base_ui: Decimal | None = None
    sell_quote_ui: Decimal | None = None
    details: dict[str, Any] = field(default_factory=dict)


def simulate_pumpswap_round_trip(
    observation: VerifiedOnChainObservation,
    *,
    quote_in_ui: Decimal,
    settings: Settings | None = None,
    now: datetime | None = None,
    lp_fee_bps: int | None,
    protocol_fee_bps: int | None,
    creator_fee_bps: int | None,
    virtual_quote_reserves: int | None,
    sol_usd: Decimal | None = None,
) -> FeeAwareQuoteSimulation:
    """Simulate buy then sell on the same mocked reserves. Never executable."""

    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    paper_fee = float(settings.paper_fee_bps)
    paper_slip = float(settings.paper_slippage_bps)
    paper_max_slip = float(settings.paper_max_slippage_bps)
    min_liq = money(settings.paper_min_liquidity_usd)
    result = FeeAwareQuoteSimulation(
        status=STATUS_REJECTED,
        reject_reason=None,
        executable_quote=False,
        pool_trading_fees={
            "lp_fee_bps": lp_fee_bps if lp_fee_bps is not None else UNKNOWN,
            "protocol_fee_bps": protocol_fee_bps if protocol_fee_bps is not None else UNKNOWN,
            "creator_fee_bps": creator_fee_bps if creator_fee_bps is not None else UNKNOWN,
            "virtual_quote_reserves": virtual_quote_reserves if virtual_quote_reserves is not None else UNKNOWN,
        },
        price_impact={"buy": None, "sell": None, "reported_separately_from_fees": True},
        slippage_allowance={
            "paper_slippage_bps": paper_slip,
            "paper_max_slippage_bps": paper_max_slip,
            "applied_to_amm": False,
            "unchanged": True,
        },
        network_fee=UNKNOWN,
        priority_fee=UNKNOWN,
        total_entry_cost={
            "pool_fees_quote_raw": None,
            "price_impact": None,
            "paper_fee_bps_not_applied": paper_fee,
            "network_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "summable_all_in": False,
        },
        total_exit_cost={
            "pool_fees_quote_raw": None,
            "price_impact": None,
            "paper_fee_bps_not_applied": paper_fee,
            "network_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "summable_all_in": False,
        },
        round_trip_break_even={
            "pool_only_quote_fraction": None,
            "all_in": UNKNOWN,
            "note": "Network and priority fees are UNKNOWN and are not treated as zero.",
        },
        details={
            "mechanics_buy": BUY_MECHANICS,
            "mechanics_sell": MECHANICS,
            "buy_fee_application": BUY_FEE_APPLICATION,
            "paper_fee_bps": paper_fee,
            "paper_slippage_bps": paper_slip,
            "evaluated_at": now.isoformat(),
            "would_connect_to_orders": False,
            "security_requirements_bypassed": False,
            "gato_entry_provenance_unchanged": True,
            "cheapest_pool_is_not_safest": True,
        },
    )
    if observation.verification_status != STATUS_VERIFIED or not observation.identity_matches_observation_slot:
        result.reject_reason = (observation.reject_reasons[0] if observation.reject_reasons else "UNKNOWN_POOL_IDENTITY")
        result.executable_quote = False
        return result
    if lp_fee_bps is None or protocol_fee_bps is None or creator_fee_bps is None:
        result.reject_reason = "MISSING_FEE_DATA"
        return result
    if lp_fee_bps != DOCUMENTED_LP_FEE_BPS or protocol_fee_bps != DOCUMENTED_PROTOCOL_FEE_BPS:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        return result
    if creator_fee_bps < 0:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        return result
    if virtual_quote_reserves is not None and virtual_quote_reserves < 0:
        result.reject_reason = "UNSUPPORTED_POOL_MECHANICS"
        return result
    if virtual_quote_reserves is not None and virtual_quote_reserves > 0:
        result.reject_reason = "UNSUPPORTED_VIRTUAL_RESERVE_ASSUMPTION"
        result.details["pumpswap_amm_uses_vault_reserves_only"] = True
        result.executable_quote = False
        return result
    result.details["pumpswap_amm_uses_vault_reserves_only"] = True
    result.details["virtual_quote_reserves_not_required"] = True
    result.pool_trading_fees["virtual_quote_reserves"] = (
        0 if virtual_quote_reserves == 0 else "NOT_USED_PUMPSWAP_AMM"
    )
    recorded_liq = observation.reserve_evidence.get("liquidity_usd")
    if recorded_liq is None:
        result.details["missing_liquidity_stays_null"] = True
    else:
        if money(recorded_liq) < min_liq:
            result.reject_reason = "INSUFFICIENT_LIQUIDITY"
            return result
    if observation.base_reserve_raw is None or observation.quote_reserve_raw is None:
        result.reject_reason = "MISSING_LIQUIDITY"
        return result
    if observation.base_reserve_raw <= 0 or observation.quote_reserve_raw <= 0:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result
    if observation.base_decimals is None or observation.quote_decimals is None:
        result.reject_reason = "INVALID_TOKEN_DECIMALS"
        return result
    if observation.reserve_evidence.get("liquidity_usd") is None and observation.details.get("require_usd_liquidity"):
        result.reject_reason = "MISSING_LIQUIDITY"
        return result

    quote_scale = Decimal(10 ** int(observation.quote_decimals))
    base_scale = Decimal(10 ** int(observation.base_decimals))
    quote_in_raw = int((Decimal(quote_in_ui) * quote_scale).to_integral_value(rounding=ROUND_DOWN))
    if quote_in_raw <= 0:
        result.reject_reason = "INVALID_SIZE"
        return result
    base_raw = int(observation.base_reserve_raw)
    quote_raw = int(observation.quote_reserve_raw)
    if quote_in_raw >= quote_raw:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result

    lp_in = _ceil_bps(quote_in_raw, lp_fee_bps)
    protocol_in = _ceil_bps(quote_in_raw, protocol_fee_bps)
    creator_in = _ceil_bps(quote_in_raw, creator_fee_bps)
    fee_in = lp_in + protocol_in + creator_in
    net_in = quote_in_raw - fee_in
    if net_in <= 0:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result
    effective_quote = quote_raw
    base_out = (base_raw * net_in) // (effective_quote + net_in)
    if base_out <= 0:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result
    mid_before = Decimal(effective_quote) / Decimal(base_raw)
    mid_after_buy = Decimal(effective_quote + net_in) / Decimal(base_raw - base_out)
    buy_impact = (mid_after_buy - mid_before) / mid_before if mid_before > 0 else None
    if buy_impact is not None and buy_impact * Decimal("10000") > Decimal(str(paper_max_slip)):
        result.reject_reason = "HIGH_PRICE_IMPACT"
        result.price_impact["buy"] = str(buy_impact)
        result.details["price_impact_vs_paper_max_slippage_bps"] = str(buy_impact * Decimal("10000"))
        result.executable_quote = False
        return result

    base_after = base_raw - base_out
    quote_after = quote_raw + net_in
    if base_after <= 0 or quote_after <= 0:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result
    gross_out = (quote_after * base_out) // (base_after + base_out)
    lp_out = _ceil_bps(gross_out, lp_fee_bps)
    protocol_out = _ceil_bps(gross_out, protocol_fee_bps)
    creator_out = _ceil_bps(gross_out, creator_fee_bps)
    fee_out = lp_out + protocol_out + creator_out
    if fee_out >= gross_out:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result
    vault_outflow = gross_out - lp_out
    if vault_outflow > quote_after:
        result.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return result
    net_out = gross_out - fee_out
    mid_after_sell = Decimal(quote_after - vault_outflow) / Decimal(base_after + base_out)
    sell_impact = (mid_after_buy - mid_after_sell) / mid_after_buy if mid_after_buy > 0 else None

    buy_ui = Decimal(base_out) / base_scale
    sell_ui = Decimal(net_out) / quote_scale
    pool_round_trip = (Decimal(quote_in_raw) - Decimal(net_out)) / Decimal(quote_in_raw)

    result.status = STATUS_ESTIMATED
    result.reject_reason = None
    result.buy_base_ui = buy_ui
    result.sell_quote_ui = sell_ui
    result.price_impact["buy"] = str(buy_impact) if buy_impact is not None else None
    result.price_impact["sell"] = str(sell_impact) if sell_impact is not None else None
    result.total_entry_cost.update(
        {
            "pool_fees_quote_raw": fee_in,
            "price_impact": str(buy_impact) if buy_impact is not None else None,
            "quote_in_raw": quote_in_raw,
            "base_out_raw": base_out,
            "sol_usd": str(sol_usd) if sol_usd is not None else UNKNOWN,
        }
    )
    result.total_exit_cost.update(
        {
            "pool_fees_quote_raw": fee_out,
            "price_impact": str(sell_impact) if sell_impact is not None else None,
            "quote_out_net_raw": net_out,
        }
    )
    result.round_trip_break_even.update(
        {
            "pool_only_quote_fraction": str(pool_round_trip),
            "all_in": UNKNOWN,
            "meaning": "WSOL lost to pool fees + impact on buy-then-sell; excludes UNKNOWN network/priority and unapplied paper haircut.",
        }
    )
    result.details["min_liquidity_usd"] = str(min_liq)
    result.details["quote_size_below_quote_vault"] = True
    result.executable_quote = False
    return result
