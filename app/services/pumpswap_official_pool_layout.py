"""Official PumpSwap Pool layout from @pump-fun/pump-swap-sdk 2.1.0 types.

Sequential fields through POOL_SIZE=287. Extra bytes after 287 are not interpreted.
Shorter accounts do not coerce missing fields to zero in this decoder: they are UNKNOWN.
"""

from __future__ import annotations

from typing import Any

from app.services.pumpswap_liquidity import POOL_DISCRIMINATOR, PUMPSWAP_PROGRAM
from app.services.pumpswap_official_layout import BONDING_CURVE_PROGRAM_ID
from app.services.pumpswap_pool_layout import DOCUMENTED_POOL_BYTES, pool_account_bytes
from app.services.pumpswap_virtual_reserves import UNKNOWN, decode_i128_le
from app.services.solana_pda import b58decode, b58encode, find_program_address

POOL_SIZE = 287
POOL_ACCOUNT_NEW_SIZE = 301
DEFAULT_PUBKEY = "11111111111111111111111111111111"

OFFICIAL_POOL_FIELDS: tuple[tuple[str, str, int], ...] = (
    ("discriminator", "u8[8]", 8),
    ("pool_bump", "u8", 1),
    ("index", "u16", 2),
    ("creator", "pubkey", 32),
    ("base_mint", "pubkey", 32),
    ("quote_mint", "pubkey", 32),
    ("lp_mint", "pubkey", 32),
    ("pool_base_token_account", "pubkey", 32),
    ("pool_quote_token_account", "pubkey", 32),
    ("lp_supply", "u64", 8),
    ("coin_creator", "pubkey", 32),
    ("is_mayhem_mode", "bool", 1),
    ("is_cashback_coin", "bool", 1),
    ("virtual_quote_reserves", "i128", 16),
    ("creator_fee_bps", "u64", 8),
    ("can_edit_creator_fee", "bool", 1),
    ("is_holder_reward", "bool", 1),
    ("protocol_fees", "u64", 8),
    ("creator_fees", "u64", 8),
)

assert sum(item[2] for item in OFFICIAL_POOL_FIELDS) == POOL_SIZE
assert DOCUMENTED_POOL_BYTES == 243


def pump_pool_authority_pda(base_mint: str) -> str:
    raw, _ = find_program_address([b"pool-authority", b58decode(base_mint)], b58decode(BONDING_CURVE_PROGRAM_ID))
    return b58encode(raw)


def is_canonical_pump_pool(creator: str, base_mint: str) -> bool:
    return creator == pump_pool_authority_pda(base_mint)


def _decode_field(kind: str, chunk: bytes) -> Any:
    if kind == "u8[8]":
        return chunk.hex()
    if kind == "pubkey":
        return b58encode(chunk)
    if kind == "u64":
        return int.from_bytes(chunk, "little", signed=False)
    if kind == "u16":
        return int.from_bytes(chunk, "little", signed=False)
    if kind == "u8":
        return chunk[0]
    if kind == "bool":
        return bool(chunk[0])
    if kind == "i128":
        return decode_i128_le(chunk)
    return chunk.hex()


def decode_official_pool(raw: bytes | None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "REJECTED",
        "reject_reason": None,
        "expected_bytes": POOL_SIZE,
        "data_len": len(raw) if raw is not None else None,
        "fields": {},
        "unknown_trailing_bytes": 0,
        "missing_fields": [],
        "canonical_pump_pool": None,
        "executable_quote": False,
    }
    if not raw:
        result["reject_reason"] = "MISSING_ACCOUNT"
        return result
    result["data_len"] = len(raw)
    if len(raw) < 8 or raw[:8] != POOL_DISCRIMINATOR:
        result["reject_reason"] = "UNSUPPORTED_REVISION"
        result["actual_discriminator_hex"] = (raw[:8].hex() if raw else None)
        return result
    offset = 0
    decoded: dict[str, Any] = {}
    missing: list[str] = []
    for name, kind, size in OFFICIAL_POOL_FIELDS:
        if offset + size > len(raw):
            missing.append(name)
            decoded[name] = UNKNOWN
            decoded[f"{name}_offset"] = offset
            offset += size
            continue
        decoded[name] = _decode_field(kind, raw[offset : offset + size])
        decoded[f"{name}_offset"] = offset
        offset += size
    extra = raw[offset:] if len(raw) > POOL_SIZE else b""
    if missing:
        result["fields"] = decoded
        result["missing_fields"] = missing
        result["unknown_trailing_bytes"] = max(0, len(raw) - min(offset, len(raw)))
        result["status"] = "INSPECTED"
        result["reject_reason"] = "PARTIAL_LAYOUT"
        return result
    result["fields"] = decoded
    result["unknown_trailing_bytes"] = len(extra)
    result["extra_bytes"] = len(extra)
    creator = decoded.get("creator")
    base_mint = decoded.get("base_mint")
    if isinstance(creator, str) and isinstance(base_mint, str):
        result["canonical_pump_pool"] = is_canonical_pump_pool(creator, base_mint)
        result["pool_authority_pda"] = pump_pool_authority_pda(base_mint)
    if extra:
        result["status"] = "INSPECTED"
        result["reject_reason"] = "UNKNOWN_TRAILING_FIELDS"
        return result
    result["status"] = "INSPECTED"
    result["reject_reason"] = None
    return result


def stage18_pool_account(record: dict[str, Any]) -> dict[str, Any] | None:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    if not isinstance(snap, dict) or not isinstance(snap.get("rpc_result"), dict):
        return None
    values = snap["rpc_result"].get("value") if isinstance(snap["rpc_result"].get("value"), list) else []
    if not values or not isinstance(values[0], dict):
        return None
    return values[0]


def decode_stage18_pool(record: dict[str, Any]) -> dict[str, Any]:
    account = stage18_pool_account(record)
    raw = pool_account_bytes(account)
    decoded = decode_official_pool(raw)
    decoded["owner"] = (account or {}).get("owner")
    decoded["owner_ok"] = decoded.get("owner") == PUMPSWAP_PROGRAM
    return decoded


def encode_official_pool(
    *,
    base_mint: str,
    quote_mint: str,
    base_vault: str,
    quote_vault: str,
    creator: str,
    coin_creator: str,
    lp_mint: str | None = None,
    bump: int = 254,
    index: int = 0,
    lp_supply: int = 0,
    is_mayhem_mode: bool = False,
    is_cashback_coin: bool = False,
    virtual_quote_reserves: int = 0,
    creator_fee_bps: int = 0,
    can_edit_creator_fee: bool = False,
    is_holder_reward: bool = False,
    protocol_fees: int = 0,
    creator_fees: int = 0,
    extra: bytes = b"",
) -> bytes:
    """Test helper for the 287-byte SDK Pool layout. Does not invent unknown trailing fields."""

    from app.services.pumpswap_virtual_reserves import encode_i128_le

    raw = bytearray(POOL_SIZE)
    raw[0:8] = POOL_DISCRIMINATOR
    raw[8] = bump
    raw[9:11] = int(index).to_bytes(2, "little")
    raw[11:43] = b58decode(creator)
    raw[43:75] = b58decode(base_mint)
    raw[75:107] = b58decode(quote_mint)
    raw[107:139] = b58decode(lp_mint or base_mint)
    raw[139:171] = b58decode(base_vault)
    raw[171:203] = b58decode(quote_vault)
    raw[203:211] = int(lp_supply).to_bytes(8, "little")
    raw[211:243] = b58decode(coin_creator)
    raw[243] = 1 if is_mayhem_mode else 0
    raw[244] = 1 if is_cashback_coin else 0
    raw[245:261] = encode_i128_le(virtual_quote_reserves)
    raw[261:269] = int(creator_fee_bps).to_bytes(8, "little")
    raw[269] = 1 if can_edit_creator_fee else 0
    raw[270] = 1 if is_holder_reward else 0
    raw[271:279] = int(protocol_fees).to_bytes(8, "little")
    raw[279:287] = int(creator_fees).to_bytes(8, "little")
    return bytes(raw) + extra
