"""Pump-fees FeeConfig layout from @pump-fun/pump-swap-sdk 2.1.0. PAPER_ONLY.

Offsets and sizes come from offlinePumpAmm.ts (FEE_CONFIG_SIZE_*, FEE_CONFIG_FEE_TIERS_OFFSET)
and pda.ts (PUMP_FEE_PROGRAM_ID, seeds fee_config + PumpSwap program id).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM
from app.services.pumpswap_official_layout import BONDING_CURVE_PROGRAM_ID
from app.services.pumpswap_pool_layout import pool_account_bytes
from app.services.pumpswap_sdk_reference import SdkFeeConfig, SdkFees, SdkFeeTier, is_zero_fees
from app.services.solana_pda import b58decode, b58encode, find_program_address

PUMP_FEE_PROGRAM_ID = "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ"
FEE_CONFIG_SEED = b"fee_config"
FEE_CONFIG_DISCRIMINATOR = hashlib.sha256(b"account:FeeConfig").digest()[:8]
FEE_CONFIG_SIZE_PRE_STABLE = 2512
FEE_CONFIG_SIZE_POST_STABLE = 4073
FEE_CONFIG_SIZE_POST_EXOTIC = 4097
FEE_CONFIG_FEE_TIERS_OFFSET = 8 + 1 + 32 + 24
FEES_SIZE = 24
FEE_TIER_SIZE = 16 + FEES_SIZE
SDK_GOLDEN_PUMP_AMM_FEE_CONFIG = "5PHirr8joyTMp9JMm6nW7hNDVyEYdkzDqazxPD7RaTjx"
MISSING_FEE_CONFIG = "MISSING_FEE_ACCOUNT"
WRONG_FEE_PROGRAM = "WRONG_PROGRAM"
UNSUPPORTED_FEE_CONFIG = "UNSUPPORTED_CONFIG_LAYOUT"


def pump_amm_fee_config_pda() -> tuple[str, int]:
    raw, bump = find_program_address(
        [FEE_CONFIG_SEED, b58decode(PUMPSWAP_PROGRAM)],
        b58decode(PUMP_FEE_PROGRAM_ID),
    )
    return b58encode(raw), bump


def pump_bonding_fee_config_pda() -> tuple[str, int]:
    """FeeConfig for the bonding-curve program. Not used for PumpSwap swaps."""

    raw, bump = find_program_address(
        [FEE_CONFIG_SEED, b58decode(BONDING_CURVE_PROGRAM_ID)],
        b58decode(PUMP_FEE_PROGRAM_ID),
    )
    return b58encode(raw), bump


def _read_fees(raw: bytes, offset: int) -> tuple[SdkFees, int]:
    lp = int.from_bytes(raw[offset : offset + 8], "little")
    protocol = int.from_bytes(raw[offset + 8 : offset + 16], "little")
    creator = int.from_bytes(raw[offset + 16 : offset + 24], "little")
    return SdkFees(lp, protocol, creator), offset + FEES_SIZE


def _read_tier_vec(raw: bytes, offset: int) -> tuple[list[SdkFeeTier], int]:
    if offset + 4 > len(raw):
        raise ValueError("FeeConfig fee tier vector length runs past the account data")
    count = int.from_bytes(raw[offset : offset + 4], "little")
    offset += 4
    end = offset + count * FEE_TIER_SIZE
    if end > len(raw):
        raise ValueError("FeeConfig fee tier vector runs past the account data")
    tiers: list[SdkFeeTier] = []
    for _ in range(count):
        threshold = int.from_bytes(raw[offset : offset + 16], "little")
        fees, _ = _read_fees(raw, offset + 16)
        tiers.append(SdkFeeTier(threshold, fees))
        offset += FEE_TIER_SIZE
    return tiers, offset


def decode_fee_config(raw: bytes | None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "REJECTED",
        "reject_reason": None,
        "data_len": len(raw) if raw is not None else None,
        "revision": None,
        "fields": {},
        "executable_quote": False,
    }
    if not raw:
        result["reject_reason"] = MISSING_FEE_CONFIG
        return result
    if len(raw) < FEE_CONFIG_SIZE_PRE_STABLE:
        result["reject_reason"] = UNSUPPORTED_FEE_CONFIG
        result["revision"] = "too_short"
        return result
    if raw[:8] != FEE_CONFIG_DISCRIMINATOR:
        result["reject_reason"] = UNSUPPORTED_FEE_CONFIG
        result["actual_discriminator_hex"] = raw[:8].hex()
        return result
    try:
        bump = raw[8]
        admin = b58encode(raw[9:41])
        flat_fees, _ = _read_fees(raw, 41)
        fee_tiers, offset = _read_tier_vec(raw, FEE_CONFIG_FEE_TIERS_OFFSET)
        stable: list[SdkFeeTier] = []
        exotic = SdkFees(0, 0, 0)
        revision = "PRE_STABLE"
        if len(raw) >= FEE_CONFIG_SIZE_POST_STABLE:
            stable, offset = _read_tier_vec(raw, offset)
            revision = "POST_STABLE"
        if len(raw) >= FEE_CONFIG_SIZE_POST_EXOTIC:
            if offset + FEES_SIZE > len(raw):
                raise ValueError("FeeConfig exotic flat fees run past the account data")
            exotic, offset = _read_fees(raw, offset)
            revision = "POST_EXOTIC"
    except ValueError as exc:
        result["reject_reason"] = UNSUPPORTED_FEE_CONFIG
        result["decode_error"] = str(exc)
        return result
    config = SdkFeeConfig(
        flat_fees=flat_fees,
        fee_tiers=fee_tiers,
        stable_fee_tiers=stable,
        exotic_flat_fees=exotic,
    )
    result.update(
        {
            "status": "INSPECTED",
            "reject_reason": None,
            "revision": revision,
            "discriminator_ok": True,
            "fields": {
                "bump": bump,
                "admin": admin,
                "flat_fees": flat_fees,
                "fee_tiers": fee_tiers,
                "stable_fee_tiers": stable,
                "exotic_flat_fees": exotic,
                "exotic_unset": is_zero_fees(exotic),
            },
            "sdk_fee_config": config,
        }
    )
    return result


def inspect_fee_config(account: dict[str, Any] | None, *, expected_address: str) -> dict[str, Any]:
    if account is None:
        return {
            "status": "REJECTED",
            "reject_reason": MISSING_FEE_CONFIG,
            "address": expected_address,
            "executable_quote": False,
        }
    owner = str(account.get("owner") or "")
    raw = pool_account_bytes(account)
    decoded = decode_fee_config(raw)
    decoded["address"] = expected_address
    decoded["owner"] = owner
    if owner != PUMP_FEE_PROGRAM_ID:
        decoded["status"] = "REJECTED"
        decoded["reject_reason"] = WRONG_FEE_PROGRAM
        decoded["sdk_fee_config"] = None
        return decoded
    return decoded


def encode_fee_config(
    *,
    admin: str,
    flat_fees: SdkFees,
    fee_tiers: list[SdkFeeTier],
    stable_fee_tiers: list[SdkFeeTier] | None = None,
    exotic_flat_fees: SdkFees | None = None,
    bump: int = 255,
) -> bytes:
    """Minimal Borsh FeeConfig for tests. Padded to the matching SDK size."""

    def write_fees(buf: bytearray, fees: SdkFees) -> None:
        buf.extend(int(fees.lp_fee_bps).to_bytes(8, "little"))
        buf.extend(int(fees.protocol_fee_bps).to_bytes(8, "little"))
        buf.extend(int(fees.creator_fee_bps).to_bytes(8, "little"))

    def write_tiers(buf: bytearray, tiers: list[SdkFeeTier]) -> None:
        buf.extend(len(tiers).to_bytes(4, "little"))
        for tier in tiers:
            buf.extend(int(tier.market_cap_lamports_threshold).to_bytes(16, "little"))
            write_fees(buf, tier.fees)

    raw = bytearray()
    raw.extend(FEE_CONFIG_DISCRIMINATOR)
    raw.append(bump)
    raw.extend(b58decode(admin))
    write_fees(raw, flat_fees)
    write_tiers(raw, fee_tiers)
    if stable_fee_tiers is None and exotic_flat_fees is None:
        if len(raw) < FEE_CONFIG_SIZE_PRE_STABLE:
            raw.extend(b"\x00" * (FEE_CONFIG_SIZE_PRE_STABLE - len(raw)))
        return bytes(raw)
    write_tiers(raw, list(stable_fee_tiers or []))
    if exotic_flat_fees is None:
        if len(raw) < FEE_CONFIG_SIZE_POST_STABLE:
            raw.extend(b"\x00" * (FEE_CONFIG_SIZE_POST_STABLE - len(raw)))
        return bytes(raw)
    write_fees(raw, exotic_flat_fees)
    if len(raw) < FEE_CONFIG_SIZE_POST_EXOTIC:
        raw.extend(b"\x00" * (FEE_CONFIG_SIZE_POST_EXOTIC - len(raw)))
    return bytes(raw)


def load_sdk_mainnet_feeconfig_bytes(root: Path | None = None) -> bytes:
    base = root or Path(__file__).resolve().parents[2]
    path = base / "vendor" / "pump-fun-pump-swap-sdk" / "src" / "__tests__" / "feeConfigMainnetFixture.ts"
    text = path.read_text(encoding="utf-8")
    idx = text.find("MAINNET_FEE_CONFIG_DATA_BASE64")
    if idx < 0:
        raise FileNotFoundError("MAINNET_FEE_CONFIG_DATA_BASE64 missing")
    import base64

    parts = re.findall(r'"([A-Za-z0-9+/]+=*)"', text[idx:])
    return base64.b64decode("".join(parts))
