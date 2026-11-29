"""PumpSwap fee-configuration research. PAPER_ONLY. Offline documentation.

No PumpSwap IDL file exists in this repository. Layouts below are encoded from
the published PumpSwap Anchor account names for program
pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA. Discriminators are hashed locally
as sha256(b'account:<Name>')[:8]. On-chain bytes were not fetched in Stage 17.

Status of GlobalConfig field offsets: DOCUMENTATION_CANDIDATE until a same-slot
account snapshot verifies size and discriminator. The 58-byte Pool tail is not
decoded here.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, GATO_POOL
from app.services.pumpswap_pool_layout import (
    DOCUMENTED_POOL_BYTES,
    UNKNOWN,
    pool_account_bytes,
)
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.services.solana_pda import b58decode, b58encode, find_program_address

GLOBAL_CONFIG_SEED = b"global_config"
GLOBAL_CONFIG_DISCRIMINATOR = hashlib.sha256(b"account:GlobalConfig").digest()[:8]
# Anchor GlobalConfig (candidate): admin, lp_fee u64, protocol_fee u64, disable u8,
# protocol_fee_recipients [Pubkey; 8], coin_creator_fee u64.
ADMIN_OFF = 8
LP_FEE_OFF = 40
PROTOCOL_FEE_OFF = 48
DISABLE_OFF = 56
RECIPIENTS_OFF = 57
CREATOR_FEE_OFF = 313
MIN_GLOBAL_CONFIG_BYTES = 321
PUMP_BONDING_CURVE_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
CROSS_SLOT_FEE_EVIDENCE = "CROSS_SLOT_FEE_EVIDENCE"
MISSING_FEE_ACCOUNT = "MISSING_FEE_ACCOUNT"
UNSUPPORTED_CONFIG_LAYOUT = "UNSUPPORTED_CONFIG_LAYOUT"
MAX_SUPPORTED_FEE_BPS = 9999
LAYOUT_SOURCE = (
    "Candidate PumpSwap Anchor GlobalConfig for pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA. "
    "Not present in-repo as IDL. Not verified against live bytes in Stage 17."
)


def pumpswap_global_config_pda() -> tuple[str, int]:
    raw, bump = find_program_address([GLOBAL_CONFIG_SEED], b58decode(PUMPSWAP_PROGRAM))
    return b58encode(raw), bump


@dataclass
class GlobalConfigInspection:
    status: str
    reject_reason: str | None
    program_id: str
    address: str
    bump: int
    data_len: int | None = None
    admin: str | None = None
    lp_fee_basis_points: int | None = None
    protocol_fee_basis_points: int | None = None
    coin_creator_fee_basis_points: int | None = None
    disable_flags: int | None = None
    extra_undocumented_bytes: int = 0
    protocol_fee_recipients: list[str] = field(default_factory=list)
    context_slot: int | None = None
    layout_status: str = "DOCUMENTATION_CANDIDATE"
    notes: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def inspect_pumpswap_global_config(
    account: dict[str, Any] | None,
    *,
    context_slot: int | None = None,
    expected_address: str | None = None,
) -> GlobalConfigInspection:
    address, bump = pumpswap_global_config_pda()
    result = GlobalConfigInspection(
        status="REJECTED",
        reject_reason=None,
        program_id=PUMPSWAP_PROGRAM,
        address=address,
        bump=bump,
        context_slot=context_slot,
        notes=[
            LAYOUT_SOURCE,
            "LP/protocol/creator fee rates are configuration fields, not Pool constants.",
            "Fee parameters can be updated by the program admin; they are not immortal.",
        ],
        details={
            "seed": GLOBAL_CONFIG_SEED.decode("ascii"),
            "min_bytes": MIN_GLOBAL_CONFIG_BYTES,
            "discriminator_hex": GLOBAL_CONFIG_DISCRIMINATOR.hex(),
            "unknown_fees_treated_as_zero": False,
        },
    )
    if expected_address is not None and expected_address != address:
        result.reject_reason = "WRONG_ACCOUNT"
        return result
    if account is None:
        result.reject_reason = MISSING_FEE_ACCOUNT
        result.notes.append("GlobalConfig was not in the Stage 15 ledger.")
        return result
    owner = str(account.get("owner") or "")
    if owner != PUMPSWAP_PROGRAM:
        result.reject_reason = "WRONG_PROGRAM"
        return result
    raw = pool_account_bytes(account)
    if raw is None:
        result.reject_reason = "INVALID_ACCOUNT_DATA"
        return result
    result.data_len = len(raw)
    if len(raw) < MIN_GLOBAL_CONFIG_BYTES:
        result.reject_reason = "TRUNCATED_ACCOUNT"
        return result
    if raw[:8] != GLOBAL_CONFIG_DISCRIMINATOR:
        result.reject_reason = "UNSUPPORTED_POOL_VERSION"
        result.details["actual_discriminator_hex"] = raw[:8].hex()
        return result
    result.admin = b58encode(raw[ADMIN_OFF:LP_FEE_OFF])
    result.lp_fee_basis_points = int.from_bytes(raw[LP_FEE_OFF:PROTOCOL_FEE_OFF], "little")
    result.protocol_fee_basis_points = int.from_bytes(raw[PROTOCOL_FEE_OFF:DISABLE_OFF], "little")
    result.disable_flags = raw[DISABLE_OFF]
    result.coin_creator_fee_basis_points = int.from_bytes(raw[CREATOR_FEE_OFF:MIN_GLOBAL_CONFIG_BYTES], "little")
    result.protocol_fee_recipients = [
        b58encode(raw[RECIPIENTS_OFF + index * 32 : RECIPIENTS_OFF + (index + 1) * 32]) for index in range(8)
    ]
    result.extra_undocumented_bytes = max(0, len(raw) - MIN_GLOBAL_CONFIG_BYTES)
    layout_error = classify_global_config_fees(result)
    if layout_error:
        result.status = "REJECTED"
        result.reject_reason = layout_error
        return result
    result.status = "INSPECTED"
    result.reject_reason = None
    result.details["layout_verified_on_chain"] = False
    result.details["values_are_not_executable_quote_inputs_until_same_slot"] = True
    result.details["exact_candidate_size"] = len(raw) == MIN_GLOBAL_CONFIG_BYTES
    return result


def classify_global_config_fees(result: GlobalConfigInspection) -> str | None:
    fees = (
        result.lp_fee_basis_points,
        result.protocol_fee_basis_points,
        result.coin_creator_fee_basis_points,
    )
    if any(value is None or value < 0 or value > MAX_SUPPORTED_FEE_BPS for value in fees):
        return UNSUPPORTED_CONFIG_LAYOUT
    if result.lp_fee_basis_points == 0 and result.protocol_fee_basis_points == 0:
        return UNSUPPORTED_CONFIG_LAYOUT
    if len(result.protocol_fee_recipients) != 8:
        return UNSUPPORTED_CONFIG_LAYOUT
    return None


def match_fee_slot_to_snapshot(*, snapshot_slot: int | None, fee_slot: int | None) -> str | None:
    if snapshot_slot is None or fee_slot is None:
        return "MISSING_CONTEXT_SLOT"
    if int(snapshot_slot) != int(fee_slot):
        return CROSS_SLOT_FEE_EVIDENCE
    return None


def encode_pumpswap_global_config(
    *,
    admin: str,
    lp_fee_basis_points: int,
    protocol_fee_basis_points: int,
    coin_creator_fee_basis_points: int,
    disable_flags: int = 0,
    extra: bytes = b"",
) -> bytes:
    raw = bytearray(MIN_GLOBAL_CONFIG_BYTES)
    raw[0:8] = GLOBAL_CONFIG_DISCRIMINATOR
    raw[ADMIN_OFF:LP_FEE_OFF] = b58decode(admin)
    raw[LP_FEE_OFF:PROTOCOL_FEE_OFF] = int(lp_fee_basis_points).to_bytes(8, "little")
    raw[PROTOCOL_FEE_OFF:DISABLE_OFF] = int(protocol_fee_basis_points).to_bytes(8, "little")
    raw[DISABLE_OFF] = int(disable_flags) & 0xFF
    raw[CREATOR_FEE_OFF:MIN_GLOBAL_CONFIG_BYTES] = int(coin_creator_fee_basis_points).to_bytes(8, "little")
    return bytes(raw) + extra


def pumpswap_fee_research() -> dict[str, Any]:
    address, bump = pumpswap_global_config_pda()
    return {
        "sources": {
            "in_repo_idl": False,
            "stage15_ledger": "data/stage15_live/rpc_ledger.json",
            "stage16_analysis": "app.services.stage16_fee_analysis",
            "pool_decoder": "app.services.pumpswap_liquidity.decode_pumpswap_pool",
            "global_config_layout": LAYOUT_SOURCE,
            "live_http": False,
            "live_rpc": False,
        },
        "pool": {
            "program_id": PUMPSWAP_PROGRAM,
            "discriminator": "sha256(b'account:Pool')[:8]",
            "documented_bytes": DOCUMENTED_POOL_BYTES,
            "stage15_live_bytes": 301,
            "undocumented_tail_bytes": 58,
            "tail_decoded": False,
            "contains_fee_bps": False,
            "contains_virtual_reserves": False,
            "coin_creator_is_pubkey_not_bps": True,
        },
        "global_config": {
            "program_id": PUMPSWAP_PROGRAM,
            "address": address,
            "bump": bump,
            "seed": GLOBAL_CONFIG_SEED.decode("ascii"),
            "discriminator": "sha256(b'account:GlobalConfig')[:8]",
            "min_bytes": MIN_GLOBAL_CONFIG_BYTES,
            "layout_status": "DOCUMENTATION_CANDIDATE",
            "fields": [
                "admin: Pubkey @ 8",
                "lp_fee_basis_points: u64 @ 40",
                "protocol_fee_basis_points: u64 @ 48",
                "disable_flags: u8 @ 56",
                "protocol_fee_recipients: [Pubkey; 8] @ 57",
                "coin_creator_fee_basis_points: u64 @ 313",
            ],
            "in_stage15_ledger": False,
        },
        "creator_fee": {
            "configured_on": "GlobalConfig.coin_creator_fee_basis_points (candidate)",
            "recipient": "Pool.coin_creator (documented pubkey at offset 211)",
            "scope": "global rate, pool-specific recipient",
            "depends_on_account_state": True,
            "can_change_over_time": True,
            "must_match_reserve_slot": True,
            "assumed_zero": False,
            "stage15_rate": UNKNOWN,
        },
        "virtual_reserves": {
            "required_for_pumpswap_amm": False,
            "pumpswap_uses_vault_balances": True,
            "bonding_curve_program": PUMP_BONDING_CURVE_PROGRAM,
            "bonding_curve_not_used_for_pumpswap_swaps": True,
            "invented_quantities": False,
        },
        "lp_protocol_fees": {
            "mha_assumption_lp_bps": DOCUMENTED_LP_FEE_BPS,
            "mha_assumption_protocol_bps": DOCUMENTED_PROTOCOL_FEE_BPS,
            "on_chain_status": "UNVERIFIED_CONFIGURATION",
            "fixed_program_constants": False,
            "configuration_dependent": True,
            "may_be_version_or_admin_dependent": True,
            "pool_account_dependent": False,
            "silently_promoted_to_verified": False,
            "paper_fee_bps_unchanged": True,
        },
        "future_readonly_rpc_plan": future_rpc_plan(address),
        "executable_quote": False,
    }


def future_rpc_plan(global_config_address: str | None = None) -> dict[str, Any]:
    address, _bump = pumpswap_global_config_pda()
    target = global_config_address or address
    return {
        "executed": False,
        "why_not_one_globalconfig_read": (
            "A later GlobalConfig slot cannot be merged into Stage 15 slot "
            "472526751. CROSS_SLOT_FEE_EVIDENCE."
        ),
        "required_accounts": [
            GATO_POOL,
            "base_vault GH91CTk66aLp2eqcjMUFBmYCQzBonGSpFFoqbt7ZJVbv",
            "quote_vault 3pcj98B9o7gWRKQs1bwnMYr2Cc3mnRhC4mFpEJMKweud",
            "base_mint HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump",
            "quote_mint So11111111111111111111111111111111111111112",
            f"global_config {target}",
        ],
        "methods": ["getMultipleAccounts", "getBlockTime"],
        "minimum_http_posts": 2,
        "retries": 0,
        "slot_policy": "All six accounts from one getMultipleAccounts context.slot; getBlockTime of that slot only.",
        "reject": [
            MISSING_FEE_ACCOUNT,
            "WRONG_PROGRAM",
            "UNSUPPORTED_POOL_VERSION",
            "TRUNCATED_ACCOUNT",
            CROSS_SLOT_FEE_EVIDENCE,
            "MISSING_BLOCK_TIME",
            "STALE_SLOT_TIME",
        ],
        "do_not_decode_pool_tail": True,
        "executable_quote": False,
    }
