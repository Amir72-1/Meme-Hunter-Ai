"""Documented PumpSwap Pool account layout. PAPER_ONLY.

Only offsets already used by MHA's Pool decoder / test encoder are read.
Creator-fee bps, protocol-fee bps, and virtual reserves are not fields of this
account in that documented layout. Extra bytes after 243 are not interpreted.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from app.services.pumpswap_liquidity import (
    MIN_POOL_BYTES,
    POOL_DISCRIMINATOR,
    PUMPSWAP_PROGRAM,
    DecodedPumpSwapPool,
    LiquidityInspectError,
    decode_pumpswap_pool,
)
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.services.solana_pda import b58encode

# encode_pumpswap_pool documents these two fields immediately after quote vault.
LP_SUPPLY_OFF = 203
LP_SUPPLY_END = 211
COIN_CREATOR_OFF = 211
DOCUMENTED_POOL_BYTES = 243
UNKNOWN = "UNKNOWN"


@dataclass
class PumpSwapPoolLayoutInspection:
    status: str
    reject_reason: str | None
    data_len: int | None
    documented_identity: DecodedPumpSwapPool | None
    lp_supply: int | None
    coin_creator: str | None
    extra_undocumented_bytes: int
    lp_fee_bps: int | object
    protocol_fee_bps: int | object
    creator_fee_bps: object
    virtual_quote_reserves: object
    fee_config_account_present: bool
    pool_version: str | None
    notes: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def pool_account_bytes(account: dict[str, Any] | None) -> bytes | None:
    if not isinstance(account, dict):
        return None
    data = account.get("data")
    if isinstance(data, list) and data:
        try:
            return base64.b64decode(str(data[0]))
        except (ValueError, TypeError):
            return None
    if isinstance(data, str):
        try:
            return base64.b64decode(data)
        except (ValueError, TypeError):
            return None
    return None


def inspect_pumpswap_pool_layout(account: dict[str, Any] | None, pool_address: str) -> PumpSwapPoolLayoutInspection:
    """Decode documented Pool fields only. Never invents fee or virtual-reserve offsets."""

    notes = [
        "LP 20 bps and protocol 5 bps are MHA assumptions pending GlobalConfig, "
        "not values read from this Pool account and not promoted to verified on-chain fees.",
        "Creator-fee bps are not Pool fields. Virtual quote reserves are not used by the "
        "PumpSwap vault AMM path. GlobalConfig was not in the Stage 15 ledger.",
        "Bytes after offset 243 are present on some live accounts and are not decoded.",
    ]
    result = PumpSwapPoolLayoutInspection(
        status="REJECTED",
        reject_reason=None,
        data_len=None,
        documented_identity=None,
        lp_supply=None,
        coin_creator=None,
        extra_undocumented_bytes=0,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=UNKNOWN,
        virtual_quote_reserves=UNKNOWN,
        fee_config_account_present=False,
        pool_version=None,
        notes=notes,
        details={
            "min_pool_bytes": MIN_POOL_BYTES,
            "documented_pool_bytes": DOCUMENTED_POOL_BYTES,
            "lp_supply_offset": LP_SUPPLY_OFF,
            "coin_creator_offset": COIN_CREATOR_OFF,
            "inferred_undocumented_offsets": False,
            "bonding_curve_mechanics_assumed": False,
            "unknown_fees_treated_as_zero": False,
            "lp_protocol_fees_on_chain_verified": False,
        },
    )
    if account is None:
        result.reject_reason = "MISSING_ACCOUNT"
        return result
    owner = str(account.get("owner") or "")
    if owner != PUMPSWAP_PROGRAM:
        result.reject_reason = "WRONG_PROGRAM"
        return result
    raw = pool_account_bytes(account)
    if raw is None:
        result.reject_reason = "INVALID_ACCOUNT_DATA"
        result.notes.append("Pool account bytes are missing; jsonParsed pool state is not used.")
        return result
    result.data_len = len(raw)
    if len(raw) < MIN_POOL_BYTES:
        result.reject_reason = "TRUNCATED_ACCOUNT"
        result.pool_version = "truncated"
        return result
    if raw[:8] != POOL_DISCRIMINATOR:
        result.reject_reason = "UNSUPPORTED_POOL_VERSION"
        result.pool_version = "unknown_discriminator"
        return result
    try:
        decoded = decode_pumpswap_pool(account, pool_address)
    except LiquidityInspectError as exc:
        result.reject_reason = exc.reason
        result.notes.append(str(exc))
        return result
    result.documented_identity = decoded
    result.pool_version = "account:Pool"
    if len(raw) < DOCUMENTED_POOL_BYTES:
        result.reject_reason = "MISSING_DOCUMENTED_TAIL"
        result.notes.append("Account ends before documented lp_supply/coin_creator tail.")
        return result
    result.lp_supply = int.from_bytes(raw[LP_SUPPLY_OFF:LP_SUPPLY_END], "little")
    result.coin_creator = b58encode(raw[COIN_CREATOR_OFF:DOCUMENTED_POOL_BYTES])
    result.extra_undocumented_bytes = max(0, len(raw) - DOCUMENTED_POOL_BYTES)
    result.details["extra_bytes_not_decoded"] = result.extra_undocumented_bytes
    result.status = "INSPECTED"
    result.reject_reason = None
    result.details["creator_fee_bps_source"] = UNKNOWN
    result.details["virtual_quote_reserves_source"] = UNKNOWN
    return result
