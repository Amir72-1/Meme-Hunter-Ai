"""Pump.fun bonding-curve layout and paper quotes. PAPER_ONLY.

Provenance, pinned without a provider request:
- pump-fun/pump-public-docs commit e244b35ba70864c029411e81ed1bbd4dee4d2926
  (2026-11-27), idl/pump.ts account bondingCurve and buyExactSolIn quote docs.
- @pump-fun/pump-sdk 4.3.1 src/bondingCurve.ts and src/fees.ts.

The account discriminator is account:BondingCurve. A longer account has
undocumented trailing bytes and stays blocked. A shorter account is accepted
only when its length is a prefix boundary of this struct; the official README
reads the missing tail as zero. PumpSwap fees are not used.
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.services.pumpswap_fee_config import PUMP_BONDING_CURVE_PROGRAM
from app.services.pumpswap_official_pool_layout import DEFAULT_PUBKEY
from app.services.pumpswap_pool_layout import pool_account_bytes
from app.services.pumpswap_sdk_reference import (
    NATIVE_MINT_2022,
    SOL_LIKE_QUOTE_MINTS,
    STABLE_QUOTE_MINTS,
    USDC_MINT,
    WSOL_MINT,
    SdkFeeConfig,
    calculate_fee_tier,
    is_zero_fees,
    sdk_fee,
)
from app.services.solana_pda import b58decode, b58encode, find_program_address

DOCS_COMMIT = "e244b35ba70864c029411e81ed1bbd4dee4d2926"
SDK_VERSION = "4.3.1"
DECODER = "inspect_pump_bonding_curve"
DISCRIMINATOR = hashlib.sha256(b"account:BondingCurve").digest()[:8]
ACCOUNT_DISCRIMINATOR = bytes((23, 183, 248, 55, 96, 216, 172, 96))
BONDING_CURVE_SEED = b"bonding-curve"
ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
ONE_BILLION_SUPPLY = 1_000_000_000_000_000
BPS_DENOM = 10_000

_FIELDS: tuple[tuple[str, str], ...] = (
    ("virtual_token_reserves", "u64"),
    ("virtual_quote_reserves", "u64"),
    ("real_token_reserves", "u64"),
    ("real_quote_reserves", "u64"),
    ("token_total_supply", "u64"),
    ("complete", "bool"),
    ("creator", "pubkey"),
    ("is_mayhem_mode", "bool"),
    ("is_cashback_coin", "bool"),
    ("quote_mint", "pubkey"),
    ("creator_fee_bps", "u64"),
    ("can_edit_creator_fee", "bool"),
    ("is_holder_reward", "bool"),
    ("creator_fee", "u64"),
    ("protocol_fees", "u64"),
    ("depth", "u8"),
    ("initial_virtual_quote_reserves", "u64"),
    ("post_complete_base_out", "u64"),
    ("post_complete_quote_in", "u64"),
    ("created_at_slot", "u64"),
    ("tax_exempt_creator", "pubkey"),
)
_WIDTH = {"u64": 8, "bool": 1, "pubkey": 32, "u8": 1}


def _prefix_lengths() -> tuple[int, ...]:
    total = 8
    lengths = []
    for _name, kind in _FIELDS:
        total += _WIDTH[kind]
        lengths.append(total)
    return tuple(lengths)


SUPPORTED_LENGTHS = _prefix_lengths()
CURRENT_ACCOUNT_LENGTH = SUPPORTED_LENGTHS[-1]
MINIMUM_ACCOUNT_LENGTH = 49


def bonding_curve_pda(mint: str) -> str:
    raw, _bump = find_program_address(
        [BONDING_CURVE_SEED, b58decode(mint)],
        b58decode(PUMP_BONDING_CURVE_PROGRAM),
    )
    return b58encode(raw)


def associated_token_address(owner: str, mint: str, token_program: str) -> str:
    raw, _bump = find_program_address(
        [b58decode(owner), b58decode(token_program), b58decode(mint)],
        b58decode(ASSOCIATED_TOKEN_PROGRAM),
    )
    return b58encode(raw)


def _read_prefix(raw: bytes) -> dict[str, Any]:
    values: dict[str, Any] = {}
    offset = 8
    for name, kind in _FIELDS:
        width = _WIDTH[kind]
        if offset + width > len(raw):
            if kind == "bool":
                values[name] = False
            elif kind == "pubkey":
                values[name] = DEFAULT_PUBKEY
            else:
                values[name] = 0
            continue
        chunk = raw[offset : offset + width]
        offset += width
        if kind == "u64":
            values[name] = int.from_bytes(chunk, "little")
        elif kind == "u8":
            values[name] = chunk[0]
        elif kind == "bool":
            values[name] = chunk != b"\x00"
        else:
            values[name] = b58encode(chunk)
    values["fields_present"] = offset
    return values


def quote_currency(quote_mint: str) -> str:
    if quote_mint in SOL_LIKE_QUOTE_MINTS:
        return "SOL"
    if quote_mint in STABLE_QUOTE_MINTS or quote_mint == USDC_MINT:
        return "USDC"
    return "OTHER"


def decode_bonding_curve(account: dict[str, Any] | None, *, pool: str, mint: str) -> dict[str, Any]:
    """Decode one curve. Unknown trailing bytes and a bad discriminator stay blocked."""

    result: dict[str, Any] = {
        "supported": False,
        "reason": "MISSING_ACCOUNT",
        "protocol": "pump_fun_bonding_curve",
        "decoder": None,
        "owner": None,
        "data_len": None,
        "quote_currency": None,
        "virtual_reserves_are_withdrawable": False,
        "fields": {},
    }
    if not isinstance(account, dict):
        return result
    owner = str(account.get("owner") or "")
    raw = pool_account_bytes(account)
    result["owner"] = owner
    result["data_len"] = None if raw is None else len(raw)
    if owner != PUMP_BONDING_CURVE_PROGRAM:
        result["reason"] = "WRONG_PROGRAM"
        return result
    if raw is None:
        result["reason"] = "INVALID_ACCOUNT_DATA"
        return result
    if raw[:8] != DISCRIMINATOR or DISCRIMINATOR != ACCOUNT_DISCRIMINATOR:
        result["reason"] = "UNSUPPORTED_BONDING_CURVE_LAYOUT"
        return result
    if len(raw) not in SUPPORTED_LENGTHS or len(raw) < MINIMUM_ACCOUNT_LENGTH:
        result["reason"] = "UNSUPPORTED_BONDING_CURVE_LAYOUT"
        result["unknown_trailing_bytes"] = len(raw) - CURRENT_ACCOUNT_LENGTH if len(raw) > CURRENT_ACCOUNT_LENGTH else None
        return result
    fields = _read_prefix(raw)
    fields["account_length"] = len(raw)
    fields["layout_version_bytes"] = len(raw)
    fields["undocumented_trailing_bytes"] = 0
    fields["virtual_reserves_are_withdrawable"] = False
    fields["virtual_reserves_are_withdrawable"] = False
    result["fields"] = fields
    result["decoder"] = DECODER
    try:
        expected = bonding_curve_pda(mint)
    except ValueError:
        result["reason"] = "BONDING_CURVE_IDENTITY_MISMATCH"
        return result
    fields["derived_bonding_curve"] = expected
    if expected != pool:
        result["reason"] = "BONDING_CURVE_IDENTITY_MISMATCH"
        return result
    currency = quote_currency(str(fields["quote_mint"]))
    result["quote_currency"] = currency
    lamports = account.get("lamports")
    fields["lamports"] = lamports if isinstance(lamports, int) and not isinstance(lamports, bool) else None
    migrated = (
        fields["virtual_token_reserves"] == 0
        and fields["virtual_quote_reserves"] == 0
        and fields["real_token_reserves"] == 0
        and fields["real_quote_reserves"] == 0
    )
    if migrated:
        result["reason"] = "BONDING_CURVE_MIGRATED"
        return result
    if fields["complete"] is True or fields["real_token_reserves"] == 0:
        result["reason"] = "BONDING_CURVE_COMPLETE"
        return result
    if currency != "SOL":
        result["reason"] = "UNSUPPORTED_QUOTE_VALUATION" if currency == "USDC" else "UNSUPPORTED_QUOTE_MINT"
        return result
    if fields["virtual_token_reserves"] <= 0 or fields["virtual_quote_reserves"] <= 0:
        result["reason"] = "BONDING_CURVE_RESERVES_UNUSABLE"
        return result
    result["supported"] = True
    result["reason"] = None
    return result


def fee_bps_for_curve(
    config: SdkFeeConfig | None,
    fields: dict[str, Any],
    *,
    mint_supply: int | None,
    creator_fee_configurable: bool | None,
) -> dict[str, Any]:
    """Schedule rates from a decoded FeeConfig. A missing schedule stays unknown."""

    if config is None or not config.fee_tiers:
        return {"supported": False, "reason": "FEE_CONFIG_MISSING"}
    creator = str(fields.get("creator") or DEFAULT_PUBKEY)
    own_rate = int(fields.get("creator_fee_bps") or 0)
    if own_rate > 0 and creator_fee_configurable is not True:
        return {"supported": False, "reason": "CREATOR_FEE_CONFIGURATION_UNVERIFIED"}
    supply = int(mint_supply or 0) if fields.get("is_mayhem_mode") is True else ONE_BILLION_SUPPLY
    if supply <= 0:
        return {"supported": False, "reason": "FEE_MARKET_CAP_SUPPLY_MISSING"}
    virtual_token = int(fields["virtual_token_reserves"])
    if virtual_token <= 0:
        return {"supported": False, "reason": "BONDING_CURVE_RESERVES_UNUSABLE"}
    market_cap = int(fields["virtual_quote_reserves"]) * supply // virtual_token
    currency = quote_currency(str(fields.get("quote_mint") or DEFAULT_PUBKEY))
    if currency == "SOL":
        schedule = calculate_fee_tier(config.fee_tiers, market_cap)
    elif currency == "USDC":
        tiers = config.stable_fee_tiers or config.fee_tiers
        schedule = calculate_fee_tier(tiers, market_cap)
    else:
        exotic = config.exotic_flat_fees
        schedule = config.flat_fees if exotic is None or is_zero_fees(exotic) else exotic
    creator_bps = own_rate if own_rate > 0 and creator_fee_configurable is True else int(schedule.creator_fee_bps)
    if creator == DEFAULT_PUBKEY:
        creator_bps = 0
    return {
        "supported": True,
        "reason": None,
        "market_cap_quote_units": market_cap,
        "fee_bps": {"dex": 0, "protocol": int(schedule.protocol_fee_bps), "creator": creator_bps},
        "lp_fee_applies": False,
        "schedule_source": "bonding_curve_fee_config",
    }


def _buy_net_from_budget(budget: int, protocol_bps: int, creator_bps: int) -> int:
    total = protocol_bps + creator_bps
    net = budget if total == 0 else budget * BPS_DENOM // (BPS_DENOM + total)
    fees = sdk_fee(net, protocol_bps) + sdk_fee(net, creator_bps)
    if net + fees > budget:
        net -= net + fees - budget
    return net


def _tokens_for_net(net: int, virtual_token: int, virtual_quote: int) -> int:
    if net <= 1:
        return 0
    base = net - 1
    return base * virtual_token // (virtual_quote + base)


def _quote_for_tokens(tokens: int, virtual_token: int, virtual_quote: int) -> int:
    if tokens <= 0 or tokens >= virtual_token:
        return 0
    return tokens * virtual_quote // (virtual_token - tokens) + 1


def _sell_gross(tokens: int, virtual_token: int, virtual_quote: int) -> int:
    if tokens <= 0:
        return 0
    return tokens * virtual_quote // (virtual_token + tokens)


def quote_buy_and_sell(
    fields: dict[str, Any],
    *,
    budget_lamports: int,
    protocol_bps: int,
    creator_bps: int,
) -> dict[str, Any]:
    """One paper round trip. Virtual reserves price the curve and are not withdrawable."""

    virtual_token = int(fields["virtual_token_reserves"])
    virtual_quote = int(fields["virtual_quote_reserves"])
    real_token = int(fields["real_token_reserves"])
    real_quote = int(fields["real_quote_reserves"])
    if budget_lamports <= 0 or virtual_token <= 0 or virtual_quote <= 0:
        return {"supported": False, "reason": "BONDING_CURVE_RESERVES_UNUSABLE"}
    net = _buy_net_from_budget(budget_lamports, protocol_bps, creator_bps)
    tokens = min(_tokens_for_net(net, virtual_token, virtual_quote), real_token)
    if tokens <= 0:
        return {"supported": False, "reason": "INSUFFICIENT_REAL_LIQUIDITY", "real_token_reserves": real_token}
    curve_cost = _quote_for_tokens(tokens, virtual_token, virtual_quote)
    protocol_fee = sdk_fee(curve_cost, protocol_bps)
    creator_fee = sdk_fee(curve_cost, creator_bps)
    if curve_cost + protocol_fee + creator_fee > budget_lamports:
        return {"supported": False, "reason": "BUY_QUOTE_EXCEEDS_BUDGET"}
    next_virtual_token = virtual_token - tokens
    next_virtual_quote = virtual_quote + curve_cost
    next_real_quote = real_quote + curve_cost
    gross = _sell_gross(tokens, next_virtual_token, next_virtual_quote)
    sell_protocol = sdk_fee(gross, protocol_bps)
    sell_creator = sdk_fee(gross, creator_bps)
    proceeds = gross - sell_protocol - sell_creator
    if gross > next_real_quote or proceeds <= 0:
        return {
            "supported": False,
            "reason": "INSUFFICIENT_REAL_LIQUIDITY",
            "real_quote_reserves": real_quote,
            "sell_gross_quote": gross,
        }
    spot = virtual_quote / virtual_token
    average = curve_cost / tokens
    impact_bps = 0 if spot <= 0 else int((average - spot) * BPS_DENOM / spot)
    multiple = (curve_cost + protocol_fee + creator_fee) / proceeds
    return {
        "supported": True,
        "reason": None,
        "tokens_out": tokens,
        "buy_net_quote": curve_cost,
        "buy_protocol_fee": protocol_fee,
        "buy_creator_fee": creator_fee,
        "buy_spend_quote": curve_cost + protocol_fee + creator_fee,
        "sell_gross_quote": gross,
        "sell_protocol_fee": sell_protocol,
        "sell_creator_fee": sell_creator,
        "sell_proceeds_quote": proceeds,
        "real_quote_reserves": real_quote,
        "real_token_reserves": real_token,
        "virtual_reserves_are_withdrawable": False,
        "price_impact_bps": impact_bps,
        "break_even_quote_multiple": multiple,
    }


def encode_bonding_curve(**overrides: Any) -> bytes:
    """Build a current 206-byte curve, or a documented shorter prefix when length is set."""

    values: dict[str, Any] = {name: (False if kind == "bool" else DEFAULT_PUBKEY if kind == "pubkey" else 0) for name, kind in _FIELDS}
    length = int(overrides.pop("length", CURRENT_ACCOUNT_LENGTH))
    values.update(overrides)
    raw = bytearray(DISCRIMINATOR)
    for name, kind in _FIELDS:
        value = values[name]
        if kind == "u64":
            raw.extend(int(value).to_bytes(8, "little"))
        elif kind == "u8":
            raw.append(int(value) & 0xFF)
        elif kind == "bool":
            raw.append(1 if value else 0)
        else:
            raw.extend(b58decode(str(value)))
    if length not in SUPPORTED_LENGTHS:
        raise ValueError("length is not a documented bonding-curve prefix")
    return bytes(raw[:length])


def curve_fee_bps_from_accounts(
    accounts: list[dict[str, Any] | None],
    fields: dict[str, Any],
    *,
    mint_supply: int | None,
    creator_fee_configurable: bool | None = None,
) -> dict[str, Any]:
    """Use the bonding-curve FeeConfig. The PumpSwap config is the other account and is ignored."""

    from app.services.pumpswap_feeconfig_layout import PUMP_FEE_PROGRAM_ID, decode_fee_config

    if len(accounts) < 2:
        return {"supported": False, "reason": "FEE_CONFIG_MISSING"}
    account = accounts[1]
    if not isinstance(account, dict) or str(account.get("owner") or "") != PUMP_FEE_PROGRAM_ID:
        return {"supported": False, "reason": "FEE_CONFIG_MISSING"}
    import base64

    data = account.get("data")
    raw = None
    if isinstance(data, list) and data and isinstance(data[0], str):
        try:
            raw = base64.b64decode(data[0], validate=True)
        except (ValueError, TypeError):
            raw = None
    decoded = decode_fee_config(raw)
    config = decoded.get("sdk_fee_config")
    if not isinstance(config, SdkFeeConfig):
        return {"supported": False, "reason": str(decoded.get("reject_reason") or "FEE_CONFIG_UNSUPPORTED")}
    priced = fee_bps_for_curve(
        config,
        fields,
        mint_supply=mint_supply,
        creator_fee_configurable=creator_fee_configurable,
    )
    if priced["supported"] is True:
        priced["fee_account_role"] = "bonding_curve_fee_config"
        priced["pumpswap_fee_config_used"] = False
    return priced
