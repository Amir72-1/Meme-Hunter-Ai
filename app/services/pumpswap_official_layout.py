"""Official PumpSwap GlobalConfig layout derived from pump-fun/pump-public-docs IDL types.

Not a copy of the IDL. Field names, types, and order come from
idl/pump_amm.json type globalConfig at the pinned commit in
vendor/pump-fun-pump-public-docs/PROVENANCE.json. License on that repo is
undeclared, so the IDL itself is not vendored.
"""

from __future__ import annotations

from typing import Any

from app.services.pumpswap_fee_config import GLOBAL_CONFIG_DISCRIMINATOR
from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM
from app.services.solana_pda import b58encode

# Anchor bool is one byte. Arrays are packed with no extra length prefix.
OFFICIAL_GLOBAL_CONFIG_FIELDS: tuple[tuple[str, str, int], ...] = (
    ("discriminator", "u8[8]", 8),
    ("admin", "pubkey", 32),
    ("lp_fee_basis_points", "u64", 8),
    ("protocol_fee_basis_points", "u64", 8),
    ("disable_flags", "u8", 1),
    ("protocol_fee_recipients", "pubkey[8]", 256),
    ("coin_creator_fee_basis_points", "u64", 8),
    ("admin_set_coin_creator_authority", "pubkey", 32),
    ("whitelist_pda", "pubkey", 32),
    ("reserved_fee_recipient", "pubkey", 32),
    ("mayhem_mode_enabled", "bool", 1),
    ("reserved_fee_recipients", "pubkey[7]", 224),
    ("is_cashback_enabled", "bool", 1),
    ("buyback_fee_recipients", "pubkey[8]", 256),
    ("buyback_basis_points", "u64", 8),
    ("boost_authority", "pubkey", 32),
    ("boost_enabled", "bool", 1),
    ("creator_fee_configurable", "bool", 1),
    ("max_configurable_creator_fee_bps", "u64", 8),
)

OFFICIAL_GLOBAL_CONFIG_BYTES = sum(item[2] for item in OFFICIAL_GLOBAL_CONFIG_FIELDS)
EXPECTED_PROGRAM_ID = PUMPSWAP_PROGRAM
BONDING_CURVE_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


def official_layout_size() -> int:
    return OFFICIAL_GLOBAL_CONFIG_BYTES


def decode_official_global_config(raw: bytes) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "REJECTED",
        "reject_reason": None,
        "expected_bytes": OFFICIAL_GLOBAL_CONFIG_BYTES,
        "data_len": len(raw) if raw is not None else None,
        "extra_bytes": None,
        "fields": {},
        "unknown_trailing_bytes": 0,
        "executable_quote": False,
    }
    if not raw:
        result["reject_reason"] = "MISSING_ACCOUNT"
        return result
    if len(raw) < OFFICIAL_GLOBAL_CONFIG_BYTES:
        result["reject_reason"] = "PARTIAL_LAYOUT"
        result["unknown_trailing_bytes"] = 0
        result["extra_bytes"] = len(raw) - OFFICIAL_GLOBAL_CONFIG_BYTES
        return result
    if raw[:8] != GLOBAL_CONFIG_DISCRIMINATOR:
        result["reject_reason"] = "UNSUPPORTED_REVISION"
        result["actual_discriminator_hex"] = raw[:8].hex()
        return result
    offset = 0
    decoded: dict[str, Any] = {}
    for name, kind, size in OFFICIAL_GLOBAL_CONFIG_FIELDS:
        chunk = raw[offset : offset + size]
        decoded[name] = _decode_field(kind, chunk)
        decoded[f"{name}_offset"] = offset
        offset += size
    extra = raw[offset:]
    result["fields"] = decoded
    result["unknown_trailing_bytes"] = len(extra)
    result["extra_bytes"] = len(extra)
    result["data_len"] = len(raw)
    if extra:
        result["status"] = "INSPECTED"
        result["reject_reason"] = "UNKNOWN_TRAILING_FIELDS"
        return result
    result["status"] = "INSPECTED"
    result["reject_reason"] = None
    return result


def _decode_field(kind: str, chunk: bytes) -> Any:
    if kind == "u8[8]":
        return chunk.hex()
    if kind == "pubkey":
        return b58encode(chunk)
    if kind.startswith("pubkey["):
        count = int(kind[7:-1])
        return [b58encode(chunk[index * 32 : (index + 1) * 32]) for index in range(count)]
    if kind == "u64":
        return int.from_bytes(chunk, "little")
    if kind in {"u8", "bool"}:
        return chunk[0] if kind == "u8" else bool(chunk[0])
    return chunk.hex()


def reject_unrelated_program(program_id: str) -> str | None:
    if program_id == BONDING_CURVE_PROGRAM_ID:
        return "UNRELATED_BONDING_CURVE_PROGRAM"
    if program_id != EXPECTED_PROGRAM_ID:
        return "INCORRECT_PROGRAM_ID"
    return None
