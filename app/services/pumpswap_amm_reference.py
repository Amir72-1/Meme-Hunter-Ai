"""Independent PumpSwap integer AMM reference. PAPER_ONLY.

Does not import production buy/sell quote functions. Used only to audit
Stage 18 historical simulations. Never an executable quote.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN
from typing import Any

FEE_SUM_INDEPENDENT_CEILS = "sum_of_independent_ceils_on_gross"
FEE_COMBINED_BPS_ONE_CEIL = "combined_bps_one_ceil"
FEE_SEQUENTIAL_ON_REMAINING = "sequential_on_remaining"
FEE_AFTER_AMM = "fees_after_constant_product"
BUY_LP_EXCLUDED_FROM_VAULT = "buy_all_fees_excluded_from_vault"
BUY_LP_STAYS_IN_VAULT = "buy_lp_stays_in_vault"
UNKNOWN = "UNKNOWN"
BPS_DENOM = 10000


def independent_ceil_bps(amount: int, bps: int) -> int:
    """Ceil(amount * bps / 10000) with integer arithmetic. Separate from production."""

    if bps == 0 or amount == 0:
        return 0
    if amount < 0 or bps < 0:
        raise ValueError("negative fee inputs are unsupported")
    return (amount * bps + (BPS_DENOM - 1)) // BPS_DENOM


def split_gross_fees(amount: int, lp_bps: int, protocol_bps: int, creator_bps: int, *, mode: str) -> tuple[int, int, int, int]:
    """Return (lp, protocol, creator, total) under an explicit fee-application mode."""

    if mode == FEE_SUM_INDEPENDENT_CEILS:
        lp = independent_ceil_bps(amount, lp_bps)
        protocol = independent_ceil_bps(amount, protocol_bps)
        creator = independent_ceil_bps(amount, creator_bps)
        return lp, protocol, creator, lp + protocol + creator
    if mode == FEE_COMBINED_BPS_ONE_CEIL:
        total_bps = lp_bps + protocol_bps + creator_bps
        total = independent_ceil_bps(amount, total_bps)
        lp = independent_ceil_bps(amount, lp_bps)
        protocol = independent_ceil_bps(amount, protocol_bps)
        creator = max(0, total - lp - protocol)
        return lp, protocol, creator, total
    if mode == FEE_SEQUENTIAL_ON_REMAINING:
        lp = independent_ceil_bps(amount, lp_bps)
        rest = amount - lp
        protocol = independent_ceil_bps(rest, protocol_bps)
        rest -= protocol
        creator = independent_ceil_bps(rest, creator_bps)
        return lp, protocol, creator, lp + protocol + creator
    raise ValueError(f"unsupported fee mode {mode}")


@dataclass
class IndependentSwapLeg:
    quote_in_raw: int | None = None
    base_in_raw: int | None = None
    base_out_raw: int | None = None
    quote_out_gross_raw: int | None = None
    quote_out_net_raw: int | None = None
    lp_fee_raw: int = 0
    protocol_fee_raw: int = 0
    creator_fee_raw: int = 0
    total_fee_raw: int = 0
    base_reserve_before: int = 0
    quote_reserve_before: int = 0
    base_reserve_after: int = 0
    quote_reserve_after: int = 0
    mid_before: Decimal | None = None
    mid_after: Decimal | None = None
    price_impact: Decimal | None = None
    reject_reason: str | None = None


@dataclass
class IndependentRoundTrip:
    status: str
    reject_reason: str | None
    fee_mode: str
    buy_vault_policy: str
    buy: IndependentSwapLeg
    sell: IndependentSwapLeg
    buy_base_ui: Decimal | None = None
    sell_quote_ui: Decimal | None = None
    round_trip_loss_fraction: Decimal | None = None
    two_way_fee_bps_model: Decimal | None = None
    executable_quote: bool = False
    network_fee: str = UNKNOWN
    priority_fee: str = UNKNOWN
    details: dict[str, Any] = field(default_factory=dict)


def _mid(quote: int, base: int) -> Decimal | None:
    if base <= 0:
        return None
    return Decimal(quote) / Decimal(base)


def independent_buy_exact_quote_in(
    *,
    base_reserve: int,
    quote_reserve: int,
    quote_in: int,
    lp_bps: int,
    protocol_bps: int,
    creator_bps: int,
    fee_mode: str = FEE_SUM_INDEPENDENT_CEILS,
    buy_vault_policy: str = BUY_LP_EXCLUDED_FROM_VAULT,
    apply_fees_after_amm: bool = False,
) -> IndependentSwapLeg:
    leg = IndependentSwapLeg(
        quote_in_raw=quote_in,
        base_reserve_before=base_reserve,
        quote_reserve_before=quote_reserve,
        mid_before=_mid(quote_reserve, base_reserve),
    )
    if quote_in <= 0 or base_reserve <= 0 or quote_reserve <= 0:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    if quote_in >= quote_reserve:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    if apply_fees_after_amm:
        base_out = (base_reserve * quote_in) // (quote_reserve + quote_in)
        if base_out <= 0:
            leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
            return leg
        lp, protocol, creator, total = split_gross_fees(quote_in, lp_bps, protocol_bps, creator_bps, mode=fee_mode)
        if total >= quote_in:
            leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
            return leg
        net_in = quote_in - total
        quote_after = quote_reserve + net_in
        if buy_vault_policy == BUY_LP_STAYS_IN_VAULT:
            quote_after = quote_reserve + quote_in - protocol - creator
        base_after = base_reserve - base_out
    else:
        lp, protocol, creator, total = split_gross_fees(quote_in, lp_bps, protocol_bps, creator_bps, mode=fee_mode)
        if total >= quote_in:
            leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
            return leg
        net_in = quote_in - total
        if net_in <= 0:
            leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
            return leg
        base_out = (base_reserve * net_in) // (quote_reserve + net_in)
        if base_out <= 0:
            leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
            return leg
        if buy_vault_policy == BUY_LP_STAYS_IN_VAULT:
            quote_after = quote_reserve + quote_in - protocol - creator
        else:
            quote_after = quote_reserve + net_in
        base_after = base_reserve - base_out
    if base_after <= 0 or quote_after <= 0:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    leg.lp_fee_raw = lp
    leg.protocol_fee_raw = protocol
    leg.creator_fee_raw = creator
    leg.total_fee_raw = total
    leg.base_out_raw = base_out
    leg.base_reserve_after = base_after
    leg.quote_reserve_after = quote_after
    leg.mid_after = _mid(quote_after, base_after)
    if leg.mid_before and leg.mid_after:
        leg.price_impact = (leg.mid_after - leg.mid_before) / leg.mid_before
    return leg


def independent_sell_exact_base_in(
    *,
    base_reserve: int,
    quote_reserve: int,
    base_in: int,
    lp_bps: int,
    protocol_bps: int,
    creator_bps: int,
    fee_mode: str = FEE_SUM_INDEPENDENT_CEILS,
) -> IndependentSwapLeg:
    leg = IndependentSwapLeg(
        base_in_raw=base_in,
        base_reserve_before=base_reserve,
        quote_reserve_before=quote_reserve,
        mid_before=_mid(quote_reserve, base_reserve),
    )
    if base_in <= 0 or base_reserve <= 0 or quote_reserve <= 0:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    gross = (quote_reserve * base_in) // (base_reserve + base_in)
    if gross <= 0:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    lp, protocol, creator, total = split_gross_fees(gross, lp_bps, protocol_bps, creator_bps, mode=fee_mode)
    if total >= gross:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    vault_outflow = gross - lp
    if vault_outflow > quote_reserve:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    net = gross - total
    base_after = base_reserve + base_in
    quote_after = quote_reserve - vault_outflow
    if base_after <= 0 or quote_after <= 0:
        leg.reject_reason = "INSUFFICIENT_LIQUIDITY"
        return leg
    leg.quote_out_gross_raw = gross
    leg.quote_out_net_raw = net
    leg.lp_fee_raw = lp
    leg.protocol_fee_raw = protocol
    leg.creator_fee_raw = creator
    leg.total_fee_raw = total
    leg.base_reserve_after = base_after
    leg.quote_reserve_after = quote_after
    leg.mid_after = _mid(quote_after, base_after)
    if leg.mid_before and leg.mid_after:
        leg.price_impact = (leg.mid_before - leg.mid_after) / leg.mid_before
    return leg


def ui_from_raw(raw: int, decimals: int) -> Decimal:
    scale = Decimal(10 ** int(decimals))
    return Decimal(raw) / scale


def raw_from_ui(ui: Decimal, decimals: int) -> int:
    scale = Decimal(10 ** int(decimals))
    return int((Decimal(ui) * scale).to_integral_value(rounding=ROUND_DOWN))


def independent_round_trip(
    *,
    base_reserve: int,
    quote_reserve: int,
    quote_in: int,
    lp_bps: int,
    protocol_bps: int,
    creator_bps: int,
    base_decimals: int,
    quote_decimals: int,
    fee_mode: str = FEE_SUM_INDEPENDENT_CEILS,
    buy_vault_policy: str = BUY_LP_EXCLUDED_FROM_VAULT,
    apply_buy_fees_after_amm: bool = False,
    sell_on_original_reserves: bool = False,
) -> IndependentRoundTrip:
    buy = independent_buy_exact_quote_in(
        base_reserve=base_reserve,
        quote_reserve=quote_reserve,
        quote_in=quote_in,
        lp_bps=lp_bps,
        protocol_bps=protocol_bps,
        creator_bps=creator_bps,
        fee_mode=fee_mode,
        buy_vault_policy=buy_vault_policy,
        apply_fees_after_amm=apply_buy_fees_after_amm,
    )
    result = IndependentRoundTrip(
        status="REJECTED",
        reject_reason=buy.reject_reason,
        fee_mode=fee_mode,
        buy_vault_policy=buy_vault_policy,
        buy=buy,
        sell=IndependentSwapLeg(),
        two_way_fee_bps_model=Decimal(lp_bps + protocol_bps + creator_bps) / Decimal(BPS_DENOM),
        details={
            "sell_used_post_buy_reserves": not sell_on_original_reserves,
            "buy_fees_applied_before_amm": not apply_buy_fees_after_amm,
            "paper_fee_bps_applied": False,
            "paper_slippage_applied": False,
            "sol_usd_invented": False,
        },
    )
    if buy.reject_reason or buy.base_out_raw is None:
        return result
    sell_base = buy.base_reserve_after if not sell_on_original_reserves else base_reserve
    sell_quote = buy.quote_reserve_after if not sell_on_original_reserves else quote_reserve
    sell = independent_sell_exact_base_in(
        base_reserve=sell_base,
        quote_reserve=sell_quote,
        base_in=buy.base_out_raw,
        lp_bps=lp_bps,
        protocol_bps=protocol_bps,
        creator_bps=creator_bps,
        fee_mode=fee_mode,
    )
    result.sell = sell
    if sell.reject_reason or sell.quote_out_net_raw is None:
        result.reject_reason = sell.reject_reason
        return result
    buy_ui = ui_from_raw(buy.base_out_raw, base_decimals)
    sell_ui = ui_from_raw(sell.quote_out_net_raw, quote_decimals)
    loss = (Decimal(quote_in) - Decimal(sell.quote_out_net_raw)) / Decimal(quote_in)
    result.status = "ESTIMATED"
    result.reject_reason = None
    result.buy_base_ui = buy_ui
    result.sell_quote_ui = sell_ui
    result.round_trip_loss_fraction = loss
    result.executable_quote = False
    return result
