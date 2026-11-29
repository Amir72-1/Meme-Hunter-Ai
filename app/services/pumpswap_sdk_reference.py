"""Python replica of @pump-fun/pump-swap-sdk 2.1.0 fee/quote helpers. PAPER_ONLY.

Not the production quote path. Not proof of on-chain execution.
Evidence label: Official SDK reference.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from app.services.pumpswap_official_layout import BONDING_CURVE_PROGRAM_ID
from app.services.pumpswap_official_pool_layout import DEFAULT_PUBKEY, is_canonical_pump_pool
from app.services.pumpswap_virtual_reserves import effective_quote_reserves

BPS_DENOM = 10_000
WSOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
NATIVE_MINT_2022 = "9pan9bMn5HatX4EJdBwg9VgCa7Uz5HL8N1m5D3NdXejP"
SOL_LIKE_QUOTE_MINTS = (DEFAULT_PUBKEY, WSOL_MINT, NATIVE_MINT_2022)
STABLE_QUOTE_MINTS = (USDC_MINT,)
PUMP_AMM_TOTAL_TOKEN_SUPPLY = 1_000_000_000_000_000
SDK_VERSION = "2.1.0"
SDK_PACKAGE = "@pump-fun/pump-swap-sdk"
EVIDENCE_SDK = "Official SDK reference"
EVIDENCE_DOCS = "Official documentation"
EVIDENCE_MHA = "MHA-generated fixture"


@dataclass(frozen=True)
class SdkFees:
    lp_fee_bps: int
    protocol_fee_bps: int
    creator_fee_bps: int


@dataclass(frozen=True)
class SdkFeeTier:
    market_cap_lamports_threshold: int
    fees: SdkFees


@dataclass
class SdkFeeConfig:
    flat_fees: SdkFees
    fee_tiers: Sequence[SdkFeeTier]
    stable_fee_tiers: Sequence[SdkFeeTier] = ()
    exotic_flat_fees: SdkFees | None = None


def ceil_div(numerator: int, denominator: int) -> int:
    """bn.js: a.add(b).subn(1).div(b) for non-negative integers."""

    if denominator == 0:
        raise ZeroDivisionError("Cannot divide by zero.")
    if numerator < 0 or denominator < 0:
        raise ValueError("ceil_div in this replica is defined for non-negative inputs")
    return (numerator + denominator - 1) // denominator


def sdk_fee(amount: int, basis_points: int) -> int:
    """util.ts fee(): ceilDiv(amount * bps, 10000). Independent per fee field."""

    if basis_points == 0 or amount == 0:
        return 0
    return ceil_div(amount * basis_points, BPS_DENOM)


def is_zero_fees(fees: SdkFees) -> bool:
    return fees.lp_fee_bps == 0 and fees.protocol_fee_bps == 0 and fees.creator_fee_bps == 0


def pool_market_cap(*, base_mint_supply: int, base_reserve: int, quote_reserve: int, is_mayhem_mode: bool = False) -> int:
    if base_reserve == 0:
        raise ZeroDivisionError("Division by zero: pool base token reserves cannot be zero")
    circulating = PUMP_AMM_TOTAL_TOKEN_SUPPLY if is_mayhem_mode else base_mint_supply
    return (quote_reserve * circulating) // base_reserve


def calculate_fee_tier(fee_tiers: Sequence[SdkFeeTier], market_cap: int) -> SdkFees:
    if not fee_tiers:
        raise ValueError("Fee tiers cannot be empty.")
    first = fee_tiers[0]
    if market_cap < first.market_cap_lamports_threshold:
        return first.fees
    for tier in reversed(list(fee_tiers)):
        if market_cap >= tier.market_cap_lamports_threshold:
            return tier.fees
    return first.fees


def fees_for_quote_mint(*, fee_config: SdkFeeConfig, is_pump_pool: bool, market_cap: int, quote_mint: str) -> SdkFees:
    if not is_pump_pool:
        return fee_config.flat_fees
    if quote_mint in SOL_LIKE_QUOTE_MINTS:
        return calculate_fee_tier(fee_config.fee_tiers, market_cap)
    if quote_mint in STABLE_QUOTE_MINTS:
        tiers = fee_config.stable_fee_tiers if fee_config.stable_fee_tiers else fee_config.fee_tiers
        return calculate_fee_tier(tiers, market_cap)
    exotic = fee_config.exotic_flat_fees
    if exotic is None or is_zero_fees(exotic):
        return fee_config.flat_fees
    return exotic


def compute_fees_bps(
    *,
    lp_fee_bps: int,
    protocol_fee_bps: int,
    creator_fee_bps: int,
    fee_config: SdkFeeConfig | None,
    creator: str,
    base_mint: str,
    base_mint_supply: int | None,
    base_reserve: int,
    quote_reserve: int,
    quote_mint: str = WSOL_MINT,
    is_mayhem_mode: bool = False,
    pool_creator_fee_bps: int | None = None,
    creator_fee_configurable: bool = False,
) -> SdkFees:
    if fee_config is None:
        return SdkFees(lp_fee_bps, protocol_fee_bps, creator_fee_bps)
    if base_mint_supply is None:
        raise ValueError("MISSING_BASE_MINT_SUPPLY")
    market_cap = pool_market_cap(
        base_mint_supply=base_mint_supply,
        base_reserve=base_reserve,
        quote_reserve=quote_reserve,
        is_mayhem_mode=is_mayhem_mode,
    )
    fees = fees_for_quote_mint(
        fee_config=fee_config,
        is_pump_pool=is_canonical_pump_pool(creator, base_mint),
        market_cap=market_cap,
        quote_mint=quote_mint,
    )
    if creator_fee_configurable and pool_creator_fee_bps is not None and pool_creator_fee_bps > 0:
        return SdkFees(fees.lp_fee_bps, fees.protocol_fee_bps, pool_creator_fee_bps)
    return fees


def creator_fee_charged(coin_creator: str, creator_fee_bps: int) -> int:
    if coin_creator == DEFAULT_PUBKEY:
        return 0
    return creator_fee_bps


def exact_quote_in_fees(spendable_quote_in: int, fees: SdkFees) -> dict[str, int]:
    total = fees.lp_fee_bps + fees.protocol_fee_bps + fees.creator_fee_bps
    net = (spendable_quote_in * BPS_DENOM) // (total + BPS_DENOM)
    if net <= 0:
        raise ValueError("The quote budget does not cover the fees.")
    lp_fee = sdk_fee(net, fees.lp_fee_bps)
    protocol_fee = sdk_fee(net, fees.protocol_fee_bps)
    coin_creator_fee = sdk_fee(net, fees.creator_fee_bps)
    excess = net + lp_fee + protocol_fee + coin_creator_fee - spendable_quote_in
    if excess > 0:
        net -= excess
        if net <= 0:
            raise ValueError("The quote budget does not cover the fees.")
    return {
        "net_quote_for_swap": net,
        "lp_fee": lp_fee,
        "protocol_fee": protocol_fee,
        "coin_creator_fee": coin_creator_fee,
    }


def buy_quote_input(
    *,
    quote: int,
    base_reserve: int,
    quote_reserve: int,
    virtual_quote_reserves: int,
    fees: SdkFees,
    coin_creator: str,
) -> dict[str, Any]:
    if base_reserve == 0 or quote_reserve == 0:
        raise ValueError("Invalid input: 'baseReserve' or 'quoteReserve' cannot be zero.")
    priced = effective_quote_reserves(
        quote_vault_balance=quote_reserve,
        virtual_quote_reserves=virtual_quote_reserves,
        protocol_fees=0,
        creator_fees=0,
    )
    if priced.status != "OK" or priced.effective_quote_reserves is None:
        raise ValueError(priced.reject_reason or "VIRTUAL_RESERVE_REJECTED")
    effective_quote_reserve = priced.effective_quote_reserves
    charged_creator = creator_fee_charged(coin_creator, fees.creator_fee_bps)
    total_fee_bps = fees.lp_fee_bps + fees.protocol_fee_bps + charged_creator
    denominator = BPS_DENOM + total_fee_bps
    effective_quote = (quote * BPS_DENOM) // denominator
    lp_fee = sdk_fee(effective_quote, fees.lp_fee_bps)
    protocol_fee = sdk_fee(effective_quote, fees.protocol_fee_bps)
    coin_creator_fee = sdk_fee(effective_quote, charged_creator)
    total_with_fees = effective_quote + lp_fee + protocol_fee + coin_creator_fee
    if total_with_fees > quote:
        effective_quote -= total_with_fees - quote
    input_amount = effective_quote - 1
    denom = effective_quote_reserve + input_amount
    if denom == 0:
        raise ValueError("Pool would be depleted; denominator is zero.")
    base_amount_out = (base_reserve * input_amount) // denom
    return {
        "base": base_amount_out,
        "internal_quote_without_fees": effective_quote,
        "lp_fee": lp_fee,
        "protocol_fee": protocol_fee,
        "coin_creator_fee": coin_creator_fee,
        "effective_quote_reserve": effective_quote_reserve,
        "input_amount_minus_one": input_amount,
        "evidence": EVIDENCE_SDK,
        "executable_quote": False,
    }


def buy_base_input(
    *,
    base: int,
    base_reserve: int,
    quote_reserve: int,
    virtual_quote_reserves: int,
    fees: SdkFees,
    coin_creator: str,
) -> dict[str, Any]:
    if base_reserve == 0 or quote_reserve == 0:
        raise ValueError("Invalid input: 'baseReserve' or 'quoteReserve' cannot be zero.")
    if base > base_reserve:
        raise ValueError("Cannot buy more base tokens than the pool reserves.")
    priced = effective_quote_reserves(
        quote_vault_balance=quote_reserve,
        virtual_quote_reserves=virtual_quote_reserves,
        protocol_fees=0,
        creator_fees=0,
    )
    if priced.status != "OK" or priced.effective_quote_reserves is None:
        raise ValueError(priced.reject_reason or "VIRTUAL_RESERVE_REJECTED")
    effective_quote_reserve = priced.effective_quote_reserves
    denominator = base_reserve - base
    if denominator == 0:
        raise ValueError("Pool would be depleted; denominator is zero.")
    quote_amount_in = ceil_div(effective_quote_reserve * base, denominator)
    charged_creator = creator_fee_charged(coin_creator, fees.creator_fee_bps)
    lp_fee = sdk_fee(quote_amount_in, fees.lp_fee_bps)
    protocol_fee = sdk_fee(quote_amount_in, fees.protocol_fee_bps)
    coin_creator_fee = sdk_fee(quote_amount_in, charged_creator)
    total_quote = quote_amount_in + lp_fee + protocol_fee + coin_creator_fee
    return {
        "internal_quote_amount": quote_amount_in,
        "ui_quote": total_quote,
        "lp_fee": lp_fee,
        "protocol_fee": protocol_fee,
        "coin_creator_fee": coin_creator_fee,
        "effective_quote_reserve": effective_quote_reserve,
        "evidence": EVIDENCE_SDK,
        "executable_quote": False,
    }


def sell_amounts(quote_amount_out: int, lp_fee: int, protocol_fee: int, coin_creator_fee: int, real_quote_reserves: int) -> dict[str, int]:
    quote_without_lp = quote_amount_out - lp_fee
    if real_quote_reserves < quote_without_lp:
        raise ValueError("Insufficient real quote reserves to cover the sell output.")
    return {
        "quote_amount_out_without_lp_fee": quote_without_lp,
        "user_quote_amount_out": quote_without_lp - coin_creator_fee - protocol_fee,
    }


def sell_base_input(
    *,
    base: int,
    base_reserve: int,
    quote_reserve: int,
    virtual_quote_reserves: int,
    fees: SdkFees,
    coin_creator: str,
    fee_buckets_total: int = 0,
) -> dict[str, Any]:
    if base_reserve == 0 or quote_reserve == 0:
        raise ValueError("Invalid input: 'baseReserve' or 'quoteReserve' cannot be zero.")
    priced = effective_quote_reserves(
        quote_vault_balance=quote_reserve,
        virtual_quote_reserves=virtual_quote_reserves,
        protocol_fees=0,
        creator_fees=0,
    )
    if priced.status != "OK" or priced.effective_quote_reserves is None:
        raise ValueError(priced.reject_reason or "VIRTUAL_RESERVE_REJECTED")
    effective_quote_reserve = priced.effective_quote_reserves
    quote_amount_out = (effective_quote_reserve * base) // (base_reserve + base)
    charged_creator = creator_fee_charged(coin_creator, fees.creator_fee_bps)
    lp_fee = sdk_fee(quote_amount_out, fees.lp_fee_bps)
    protocol_fee = sdk_fee(quote_amount_out, fees.protocol_fee_bps)
    coin_creator_fee = sdk_fee(quote_amount_out, charged_creator)
    split = sell_amounts(quote_amount_out, lp_fee, protocol_fee, coin_creator_fee, quote_reserve - fee_buckets_total)
    if split["user_quote_amount_out"] < 0:
        raise ValueError("Fees exceed total output; final quote is negative.")
    return {
        "ui_quote": split["user_quote_amount_out"],
        "internal_quote_amount_out": quote_amount_out,
        "lp_fee": lp_fee,
        "protocol_fee": protocol_fee,
        "coin_creator_fee": coin_creator_fee,
        "effective_quote_reserve": effective_quote_reserve,
        "evidence": EVIDENCE_SDK,
        "executable_quote": False,
    }


def sell_quote_input(
    *,
    quote: int,
    base_reserve: int,
    quote_reserve: int,
    virtual_quote_reserves: int,
    fees: SdkFees,
    coin_creator: str,
    fee_buckets_total: int = 0,
) -> dict[str, Any]:
    if base_reserve == 0 or quote_reserve == 0:
        raise ValueError("Invalid input: 'baseReserve' or 'quoteReserve' cannot be zero.")
    priced = effective_quote_reserves(
        quote_vault_balance=quote_reserve,
        virtual_quote_reserves=virtual_quote_reserves,
        protocol_fees=0,
        creator_fees=0,
    )
    if priced.status != "OK" or priced.effective_quote_reserves is None:
        raise ValueError(priced.reject_reason or "VIRTUAL_RESERVE_REJECTED")
    effective_quote_reserve = priced.effective_quote_reserves
    charged_creator = creator_fee_charged(coin_creator, fees.creator_fee_bps)
    total_fee = fees.lp_fee_bps + fees.protocol_fee_bps + charged_creator
    denominator = BPS_DENOM - total_fee
    raw_quote = ceil_div(quote * BPS_DENOM, denominator)
    if raw_quote >= effective_quote_reserve:
        raise ValueError("Invalid input: Desired quote amount exceeds available reserve.")
    base_amount_in = ceil_div(base_reserve * raw_quote, effective_quote_reserve - raw_quote)
    quote_amount_out = (effective_quote_reserve * base_amount_in) // (base_reserve + base_amount_in)
    lp_fee = sdk_fee(quote_amount_out, fees.lp_fee_bps)
    if quote_reserve - fee_buckets_total < quote_amount_out - lp_fee:
        raise ValueError("Insufficient real quote reserves to cover the sell output.")
    return {
        "internal_raw_quote": raw_quote,
        "base": base_amount_in,
        "evidence": EVIDENCE_SDK,
        "executable_quote": False,
    }


BONDING_CURVE_NOT_USED = BONDING_CURVE_PROGRAM_ID
