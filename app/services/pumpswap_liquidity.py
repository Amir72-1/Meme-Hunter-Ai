"""Mockable PumpSwap on-chain liquidity evidence. Not an order path.

Price timestamps stay with GeckoTerminal trades. This adapter only reads
pool + vault accounts at one shared RPC context slot and, separately,
getBlockTime(slot). HTTP retrieval time is never used as observation time.
getBlockTime is the slot's approximate wall clock, not the last vault write.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.config import Settings, get_settings
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from app.services.rpc_accounting import RpcAccounting, attach_accounting
from app.services.solana_pda import b58decode, b58encode, is_valid_pubkey
from app.services.solana_rpc import (
    RpcMultipleAccountsResult,
    SolanaRpcClient,
    SolanaRpcError,
)
from app.services.token_security import TOKEN_2022_PROGRAM, TOKEN_PROGRAM
from app.timeutil import as_utc, utc_now

PUMPSWAP_PROGRAM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
WSOL_MINT = "So11111111111111111111111111111111111111112"
GATO_MINT = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
GATO_POOL = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"
LIQUIDITY_SOURCE = "solana_rpc_pumpswap_vaults"
POOL_DISCRIMINATOR = hashlib.sha256(b"account:Pool").digest()[:8]
# Official layout: discriminator + fields through pool_quote_token_account.
MIN_POOL_BYTES = 203
BASE_MINT_OFF = 43
QUOTE_MINT_OFF = 75
LP_MINT_OFF = 107
BASE_VAULT_OFF = 139
QUOTE_VAULT_OFF = 171
SPL_TOKEN_ACCOUNT_SIZE = 165
STATUS_VERIFIED = "VERIFIED"
STATUS_REJECTED = "REJECTED"
STATUS_UNAVAILABLE = "UNAVAILABLE"
COMMITMENT_CONFIRMED = "confirmed"
# getBlockTime is integer unix seconds. Sub-second wall clocks may lag the
# truncated slot second by less than 1s; larger future deltas stay rejected.
SLOT_TIME_CLOCK_SKEW_SECONDS = 1.0
Clock = Callable[[], datetime]

LIQUIDITY_NOTE = (
    "On-chain vault balances are pool reserves at one RPC context slot, "
    "not guaranteed executable depth. getBlockTime(slot) is approximate slot "
    "time, not the last account-update time. HTTP retrieval time is not a "
    "liquidity observation timestamp."
)


@dataclass
class DecodedPumpSwapPool:
    pool_address: str
    program_id: str
    bump: int
    index: int
    creator: str
    base_mint: str
    quote_mint: str
    lp_mint: str
    pool_base_token_account: str
    pool_quote_token_account: str
    data_len: int


@dataclass
class VaultBalance:
    address: str
    mint: str
    owner: str
    token_program: str
    amount_raw: Decimal
    decimals: int
    ui_amount: Decimal
    token_standard: str


@dataclass
class OnChainLiquidityEvidence:
    pool_address: str
    expected_base_mint: str
    status: str
    reject_reason: str | None = None
    program_id: str | None = None
    base_mint: str | None = None
    quote_mint: str | None = None
    base_vault: str | None = None
    quote_vault: str | None = None
    base_amount_raw: Decimal | None = None
    quote_amount_raw: Decimal | None = None
    base_ui_amount: Decimal | None = None
    quote_ui_amount: Decimal | None = None
    base_decimals: int | None = None
    quote_decimals: int | None = None
    context_slot: int | None = None
    block_time: int | None = None
    observed_at: datetime | None = None
    freshness_basis: str = FRESHNESS_UNPROVEN
    retrieved_at: datetime | None = None
    commitment: str | None = None
    liquidity_usd: Decimal | None = None
    liquidity_source: str = LIQUIDITY_SOURCE
    notes: str = LIQUIDITY_NOTE
    errors: list[str] = field(default_factory=list)
    rpc_calls: int = 0
    rpc_successes: int = 0
    rpc_failures: int = 0
    rpc_retries: int = 0
    rpc_http_429: int = 0
    rpc_timeouts: int = 0
    rpc_other_errors: int = 0
    rpc_cache_hits: int = 0
    rpc_accounting: RpcAccounting | None = None
    attempted_at: datetime | None = None
    details: dict[str, Any] = field(default_factory=dict)


def decode_pumpswap_pool(account: dict[str, Any], pool_address: str) -> DecodedPumpSwapPool:
    owner = str(account.get("owner") or "")
    if owner != PUMPSWAP_PROGRAM:
        raise LiquidityInspectError("WRONG_PROGRAM", f"Pool owner {owner} is not PumpSwap.")
    raw = _account_bytes(account)
    if raw is None:
        raise LiquidityInspectError("INVALID_ACCOUNT_DATA", "Pool account bytes are missing.")
    if len(raw) < MIN_POOL_BYTES:
        raise LiquidityInspectError(
            "INVALID_ACCOUNT_DATA",
            f"Pool account is {len(raw)} bytes; need at least {MIN_POOL_BYTES}.",
        )
    if raw[:8] != POOL_DISCRIMINATOR:
        raise LiquidityInspectError("INVALID_ACCOUNT_DATA", "Pool discriminator is not account:Pool.")
    return DecodedPumpSwapPool(
        pool_address=pool_address,
        program_id=owner,
        bump=raw[8],
        index=int.from_bytes(raw[9:11], "little"),
        creator=_pk(raw[11:43]),
        base_mint=_pk(raw[BASE_MINT_OFF:QUOTE_MINT_OFF]),
        quote_mint=_pk(raw[QUOTE_MINT_OFF:LP_MINT_OFF]),
        lp_mint=_pk(raw[LP_MINT_OFF:BASE_VAULT_OFF]),
        pool_base_token_account=_pk(raw[BASE_VAULT_OFF:QUOTE_VAULT_OFF]),
        pool_quote_token_account=_pk(raw[QUOTE_VAULT_OFF:MIN_POOL_BYTES]),
        data_len=len(raw),
    )


def parse_token_account(
    account: dict[str, Any],
    *,
    expected_mint: str,
    expected_owner: str,
    expected_decimals: int | None,
) -> VaultBalance:
    token_program = str(account.get("owner") or "")
    if token_program not in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM}:
        raise LiquidityInspectError("WRONG_VAULT_OWNER", f"Vault program {token_program} is unsupported.")
    parsed = _parsed(account)
    if parsed is None:
        raise LiquidityInspectError(
            "UNSUPPORTED_TOKEN_LAYOUT",
            "Vault is not jsonParsed; binary Token-2022/SPL layouts are not inferred.",
        )
    if parsed.get("type") != "account":
        raise LiquidityInspectError(
            "UNSUPPORTED_TOKEN_LAYOUT",
            f"Parsed type {parsed.get('type')!r} is not a token account.",
        )
    info = parsed.get("info") if isinstance(parsed.get("info"), dict) else {}
    mint = str(info.get("mint") or "")
    owner = str(info.get("owner") or "")
    if mint != expected_mint:
        raise LiquidityInspectError("WRONG_TOKEN_MINT", f"Vault mint {mint} != {expected_mint}.")
    if owner != expected_owner:
        raise LiquidityInspectError("WRONG_VAULT_OWNER", f"Vault token-account owner {owner} != pool {expected_owner}.")
    amount_info = info.get("tokenAmount") if isinstance(info.get("tokenAmount"), dict) else {}
    decimals = _as_int(amount_info.get("decimals"))
    if decimals is None:
        raise LiquidityInspectError("INVALID_TOKEN_DECIMALS", "Vault tokenAmount.decimals is missing.")
    if expected_decimals is not None and decimals != expected_decimals:
        raise LiquidityInspectError(
            "INVALID_TOKEN_DECIMALS",
            f"Vault decimals {decimals} != mint decimals {expected_decimals}.",
        )
    raw_amount = _as_decimal(amount_info.get("amount"))
    if raw_amount is None or raw_amount < 0:
        raise LiquidityInspectError("INVALID_ACCOUNT_DATA", "Vault amount is missing or negative.")
    ui = raw_amount / (Decimal(10) ** decimals)
    return VaultBalance(
        address="",
        mint=mint,
        owner=owner,
        token_program=token_program,
        amount_raw=raw_amount,
        decimals=decimals,
        ui_amount=ui,
        token_standard="token-2022" if token_program == TOKEN_2022_PROGRAM else "spl-token",
    )


def parse_mint_decimals(account: dict[str, Any], expected_mint_program: str | None = None) -> tuple[int, str]:
    owner = str(account.get("owner") or "")
    if owner not in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM}:
        raise LiquidityInspectError("UNSUPPORTED_TOKEN_LAYOUT", f"Mint owner {owner} is not an SPL token program.")
    if expected_mint_program and owner != expected_mint_program:
        raise LiquidityInspectError("UNSUPPORTED_TOKEN_LAYOUT", "Mint program does not match the vault token program.")
    parsed = _parsed(account)
    if parsed is None or parsed.get("type") != "mint":
        raise LiquidityInspectError("UNSUPPORTED_TOKEN_LAYOUT", "Mint account is not jsonParsed mint info.")
    info = parsed.get("info") if isinstance(parsed.get("info"), dict) else {}
    extensions = info.get("extensions")
    if isinstance(extensions, list):
        for item in extensions:
            if not isinstance(item, dict):
                continue
            ext = str(item.get("extension") or item.get("extensionType") or "")
            if ext in {"transferFeeConfig", "transferFeeAmount", "confidentialTransferFeeConfig"}:
                raise LiquidityInspectError(
                    "UNSUPPORTED_TOKEN_LAYOUT",
                    "Token-2022 transfer-fee mints are not treated as plain reserve amounts.",
                )
    decimals = _as_int(info.get("decimals"))
    if decimals is None or decimals < 0 or decimals > 18:
        raise LiquidityInspectError("INVALID_TOKEN_DECIMALS", "Mint decimals are missing or out of range.")
    return decimals, owner


def parse_mint_supply(account: dict[str, Any]) -> int:
    """jsonParsed mint supply. Required for FeeConfig market-cap tiers. Missing stays missing."""

    parsed = _parsed(account)
    if parsed is None or parsed.get("type") != "mint":
        raise LiquidityInspectError("MISSING_MINT_SUPPLY", "Mint account is not jsonParsed mint info.")
    info = parsed.get("info") if isinstance(parsed.get("info"), dict) else {}
    supply = _as_int(info.get("supply"))
    if supply is None or supply < 0:
        raise LiquidityInspectError("MISSING_MINT_SUPPLY", "Mint supply is missing from jsonParsed mint info.")
    return supply


def assemble_onchain_liquidity(
    *,
    pool_address: str,
    expected_base_mint: str,
    expected_quote_mint: str,
    pool_account: dict[str, Any] | None,
    base_vault_account: dict[str, Any] | None,
    quote_vault_account: dict[str, Any] | None,
    base_mint_account: dict[str, Any] | None,
    quote_mint_account: dict[str, Any] | None,
    context_slot: int | None,
    block_time: int | None,
    now: datetime,
    settings: Settings,
    account_slots: dict[str, int] | None = None,
    commitment: str | None = COMMITMENT_CONFIRMED,
    retrieved_at: datetime | None = None,
    quote_mint_usd: Decimal | None = None,
) -> OnChainLiquidityEvidence:
    """Pure assembly. Callers must feed accounts from one getMultipleAccounts result."""

    evidence = OnChainLiquidityEvidence(
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        status=STATUS_REJECTED,
        retrieved_at=as_utc(retrieved_at) or now,
        commitment=commitment,
        context_slot=context_slot,
        block_time=block_time,
        details={
            "rpc_response_time_is_not_observation_time": True,
            "get_block_time_is_not_last_account_write": True,
            "liquidity_is_executable_depth": False,
            "required_calls": ["getMultipleAccounts", "getBlockTime"],
        },
    )
    try:
        if not is_valid_pubkey(pool_address) or not is_valid_pubkey(expected_base_mint):
            raise LiquidityInspectError("INVALID_POOL", "Pool or mint pubkey is invalid.")
        if account_slots:
            unique = {int(value) for value in account_slots.values()}
            if len(unique) > 1:
                raise LiquidityInspectError(
                    "INCONSISTENT_SLOTS",
                    "Reserve accounts were read from mixed slots; balances are not combined.",
                )
            if context_slot is not None and unique and context_slot not in unique:
                raise LiquidityInspectError(
                    "INCONSISTENT_SLOTS",
                    "Account slots do not match the shared RPC context slot.",
                )
        if context_slot is None:
            raise LiquidityInspectError("MISSING_CONTEXT_SLOT", "getMultipleAccounts omitted context.slot.")
        if pool_account is None:
            raise LiquidityInspectError("MISSING_ACCOUNT", "Pool account was not found.")
        decoded = decode_pumpswap_pool(pool_account, pool_address)
        evidence.program_id = decoded.program_id
        evidence.base_mint = decoded.base_mint
        evidence.quote_mint = decoded.quote_mint
        evidence.base_vault = decoded.pool_base_token_account
        evidence.quote_vault = decoded.pool_quote_token_account
        if decoded.base_mint != expected_base_mint:
            raise LiquidityInspectError(
                "WRONG_TOKEN_MINT",
                f"Pool base mint {decoded.base_mint} != expected {expected_base_mint}.",
            )
        if decoded.quote_mint != expected_quote_mint:
            raise LiquidityInspectError(
                "WRONG_TOKEN_MINT",
                f"Pool quote mint {decoded.quote_mint} != expected {expected_quote_mint}.",
            )
        if decoded.pool_base_token_account == pool_address or decoded.pool_quote_token_account == pool_address:
            raise LiquidityInspectError("INVALID_ACCOUNT_DATA", "Pool address is not a token vault.")
        if base_vault_account is None or quote_vault_account is None:
            raise LiquidityInspectError("MISSING_ACCOUNT", "A pool vault account was not found.")
        if base_mint_account is None or quote_mint_account is None:
            raise LiquidityInspectError("MISSING_ACCOUNT", "A mint account was not found.")
        base_decimals, base_program = parse_mint_decimals(base_mint_account)
        quote_decimals, quote_program = parse_mint_decimals(quote_mint_account)
        evidence.base_decimals = base_decimals
        evidence.quote_decimals = quote_decimals
        base_vault = parse_token_account(
            base_vault_account,
            expected_mint=decoded.base_mint,
            expected_owner=pool_address,
            expected_decimals=base_decimals,
        )
        quote_vault = parse_token_account(
            quote_vault_account,
            expected_mint=decoded.quote_mint,
            expected_owner=pool_address,
            expected_decimals=quote_decimals,
        )
        if base_vault.token_program != base_program or quote_vault.token_program != quote_program:
            raise LiquidityInspectError("UNSUPPORTED_TOKEN_LAYOUT", "Vault token program does not match mint owner.")
        if base_vault.amount_raw <= 0 or quote_vault.amount_raw <= 0:
            raise LiquidityInspectError("MISSING_LIQUIDITY", "A vault reserve is zero or empty.")
        evidence.base_amount_raw = base_vault.amount_raw
        evidence.quote_amount_raw = quote_vault.amount_raw
        evidence.base_ui_amount = base_vault.ui_amount
        evidence.quote_ui_amount = quote_vault.ui_amount
        evidence.details["base_token_standard"] = base_vault.token_standard
        evidence.details["quote_token_standard"] = quote_vault.token_standard
        if quote_mint_usd is not None:
            evidence.liquidity_usd = quote_vault.ui_amount * quote_mint_usd + (
                base_vault.ui_amount * (quote_vault.ui_amount / base_vault.ui_amount) * quote_mint_usd
                if base_vault.ui_amount > 0
                else Decimal("0")
            )
            evidence.details["liquidity_usd_is_reserve_notional"] = True
        _apply_block_time(evidence, block_time=block_time, now=now, settings=settings)
        if evidence.reject_reason:
            evidence.status = STATUS_REJECTED
            return evidence
        evidence.status = STATUS_VERIFIED
        return evidence
    except LiquidityInspectError as exc:
        evidence.status = STATUS_REJECTED
        evidence.reject_reason = exc.reason
        evidence.errors.append(str(exc))
        evidence.notes = f"{LIQUIDITY_NOTE} {exc}"
        return evidence


async def inspect_pumpswap_pool_liquidity(
    rpc: SolanaRpcClient,
    *,
    pool_address: str = GATO_POOL,
    expected_base_mint: str = GATO_MINT,
    expected_quote_mint: str = WSOL_MINT,
    settings: Settings | None = None,
    now: datetime | None = None,
    commitment: str = COMMITMENT_CONFIRMED,
    min_context_slot: int | None = None,
    quote_mint_usd: Decimal | None = None,
    clock: Clock | None = None,
) -> OnChainLiquidityEvidence:
    """Two RPC methods: getMultipleAccounts then getBlockTime. Does not place orders.

    Freshness uses a clock sampled after RPC returns. `now` is that post-RPC
    evaluation clock when tests inject one; it is not the inspect-start time.
    """

    settings = settings or get_settings()
    tick = clock or utc_now
    started = tick()
    evidence = OnChainLiquidityEvidence(
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        status=STATUS_UNAVAILABLE,
        attempted_at=started,
        retrieved_at=started,
        commitment=commitment,
        notes=LIQUIDITY_NOTE,
    )
    start = rpc.accounting.copy()
    result = evidence
    try:
        if rpc.cooldown_active():
            evidence.status = STATUS_UNAVAILABLE
            evidence.reject_reason = "RPC_COOLDOWN"
            evidence.errors.append("Solana RPC cooldown is active. No HTTP request was sent.")
            return evidence
        # Discovery learns vault pubkeys only. Reserve quantities come from the
        # later getMultipleAccounts batch, which re-reads the pool at one slot.
        first = await rpc.get_multiple_accounts(
            [pool_address],
            encoding="jsonParsed",
            commitment=commitment,
            min_context_slot=min_context_slot,
        )
        if not first.value or first.value[0] is None:
            evidence.reject_reason = "MISSING_ACCOUNT"
            evidence.errors.append("Pool account was not found.")
            evidence.status = STATUS_REJECTED
            return evidence
        try:
            decoded = decode_pumpswap_pool(first.value[0], pool_address)
        except LiquidityInspectError as exc:
            evidence.reject_reason = exc.reason
            evidence.errors.append(str(exc))
            evidence.status = STATUS_REJECTED
            return evidence
        # Vault addresses come from the discovery read, but balances are taken
        # only from this second shared-context batch (pool re-decoded there).
        snapshot = await rpc.get_multiple_accounts(
            [
                pool_address,
                decoded.pool_base_token_account,
                decoded.pool_quote_token_account,
                decoded.base_mint,
                decoded.quote_mint,
            ],
            encoding="jsonParsed",
            commitment=commitment,
            min_context_slot=first.slot,
        )
        accounts = snapshot.value
        while len(accounts) < 5:
            accounts.append(None)
        if accounts[0] is not None:
            try:
                snap_pool = decode_pumpswap_pool(accounts[0], pool_address)
            except LiquidityInspectError:
                snap_pool = None
            if snap_pool is not None and (
                snap_pool.pool_base_token_account != decoded.pool_base_token_account
                or snap_pool.pool_quote_token_account != decoded.pool_quote_token_account
            ):
                evidence.status = STATUS_REJECTED
                evidence.reject_reason = "INCONSISTENT_SLOTS"
                evidence.errors.append(
                    "Pool vault pubkeys changed between discovery and the reserve snapshot. "
                    "Balances from those reads are not combined."
                )
                result = evidence
                return evidence
        block_time: int | None = None
        if snapshot.slot is None:
            validate_at = _post_rpc_clock(now, tick)
            assembled = assemble_onchain_liquidity(
                pool_address=pool_address,
                expected_base_mint=expected_base_mint,
                expected_quote_mint=expected_quote_mint,
                pool_account=accounts[0],
                base_vault_account=accounts[1],
                quote_vault_account=accounts[2],
                base_mint_account=accounts[3],
                quote_mint_account=accounts[4],
                context_slot=None,
                block_time=None,
                now=validate_at,
                settings=settings,
                commitment=commitment,
                retrieved_at=snapshot.observed_at or validate_at,
                quote_mint_usd=quote_mint_usd,
            )
            assembled.details["freshness_clock_is_post_rpc"] = True
            assembled.details["inspect_started_at"] = started.isoformat()
            result = assembled
            return assembled
        time_call = await rpc.get_block_time(snapshot.slot)
        raw_time = time_call.result
        if raw_time is None:
            block_time = None
        else:
            try:
                block_time = int(raw_time)
            except (TypeError, ValueError):
                block_time = None
        validate_at = _post_rpc_clock(now, tick)
        assembled = assemble_onchain_liquidity(
            pool_address=pool_address,
            expected_base_mint=expected_base_mint,
            expected_quote_mint=expected_quote_mint,
            pool_account=accounts[0],
            base_vault_account=accounts[1],
            quote_vault_account=accounts[2],
            base_mint_account=accounts[3],
            quote_mint_account=accounts[4],
            context_slot=snapshot.slot,
            block_time=block_time,
            now=validate_at,
            settings=settings,
            commitment=commitment,
            retrieved_at=snapshot.observed_at or validate_at,
            quote_mint_usd=quote_mint_usd,
        )
        assembled.details["discovery_slot"] = first.slot
        assembled.details["snapshot_slot"] = snapshot.slot
        assembled.details["rpc_retrieval_at"] = (snapshot.observed_at or validate_at).isoformat()
        assembled.details["freshness_evaluated_at"] = validate_at.isoformat()
        assembled.details["freshness_clock_is_post_rpc"] = True
        assembled.details["inspect_started_at"] = started.isoformat()
        assembled.details["discovery_slot_used_only_for_addresses"] = True
        result = assembled
        return assembled
    except SolanaRpcError as exc:
        evidence.status = STATUS_UNAVAILABLE
        evidence.reject_reason = _rpc_reason(exc)
        evidence.errors.append(str(exc))
        evidence.notes = f"{LIQUIDITY_NOTE} RPC error: {exc}"
        result = evidence
        return evidence
    finally:
        attach_accounting(result, rpc.accounting.delta(start), rpc.last_attempt_at or evidence.attempted_at)


def plan_combined_quote(
    *,
    price_observed_at: datetime | None,
    liquidity: OnChainLiquidityEvidence,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Describe a future Gecko price + on-chain liquidity quote. Does not execute."""

    settings = settings or get_settings()
    window = float(settings.paper_max_quote_age_seconds)
    return {
        "price_source": "geckoterminal_pool_trades",
        "liquidity_source": LIQUIDITY_SOURCE,
        "pair_must_match_tracked_pool": True,
        "mint_must_match": True,
        "price_timestamp": price_observed_at.isoformat() if price_observed_at else None,
        "liquidity_timestamp": liquidity.observed_at.isoformat() if liquidity.observed_at else None,
        "price_freshness_seconds": window,
        "liquidity_freshness_seconds": window,
        "timestamps_are_independent": True,
        "http_retrieval_is_not_observation_time": True,
        "on_chain_block_time_is_not_last_write": True,
        "liquidity_usd_available": liquidity.liquidity_usd is not None,
        "would_connect_to_orders": False,
        "milestone_blocks_execution": True,
        "executable_if": (
            "Gecko trade maps GATO on the tracked pool, both timestamps independently "
            "pass the 60s window, vaults match pool mints, and USD valuation of reserves "
            "is separately proven. This planner does not place orders."
        ),
    }


class LiquidityInspectError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def encode_pumpswap_pool(
    *,
    base_mint: str,
    quote_mint: str,
    base_vault: str,
    quote_vault: str,
    creator: str | None = None,
    lp_mint: str | None = None,
    coin_creator: str | None = None,
    bump: int = 254,
    index: int = 0,
) -> bytes:
    """Test helper: documented PumpSwap Pool bytes. Extra tail bytes are allowed."""

    filler = _pk_bytes(creator or base_mint)
    raw = bytearray(243)
    raw[0:8] = POOL_DISCRIMINATOR
    raw[8] = bump
    raw[9:11] = int(index).to_bytes(2, "little")
    raw[11:43] = filler
    raw[BASE_MINT_OFF:QUOTE_MINT_OFF] = _pk_bytes(base_mint)
    raw[QUOTE_MINT_OFF:LP_MINT_OFF] = _pk_bytes(quote_mint)
    raw[LP_MINT_OFF:BASE_VAULT_OFF] = _pk_bytes(lp_mint or base_mint)
    raw[BASE_VAULT_OFF:QUOTE_VAULT_OFF] = _pk_bytes(base_vault)
    raw[QUOTE_VAULT_OFF:MIN_POOL_BYTES] = _pk_bytes(quote_vault)
    raw[203:211] = (0).to_bytes(8, "little")
    raw[211:243] = _pk_bytes(coin_creator or creator or base_mint)
    return bytes(raw)


def json_parsed_account(
    *,
    owner: str,
    parsed_type: str,
    info: dict[str, Any],
    program: str,
) -> dict[str, Any]:
    return {
        "owner": owner,
        "lamports": 1,
        "executable": False,
        "data": {"parsed": {"type": parsed_type, "info": info}, "program": program},
    }


def _post_rpc_clock(now: datetime | None, tick: Clock) -> datetime:
    """Freshness clock is sampled after RPC. Injected `now` is post-RPC, not inspect start."""

    injected = as_utc(now)
    return injected if injected is not None else tick()


def evaluate_slot_observation_age(
    *,
    block_time: int | None,
    now: datetime,
    settings: Settings,
    max_future_skew_seconds: float = SLOT_TIME_CLOCK_SKEW_SECONDS,
) -> tuple[datetime | None, float | None, str | None, str]:
    """Compare slot unix time to the post-RPC evaluation clock. Retrieval time is unused."""

    if block_time is None:
        return None, None, "MISSING_BLOCK_TIME", FRESHNESS_UNPROVEN
    try:
        unix = int(block_time)
    except (TypeError, ValueError):
        return None, None, "INVALID_BLOCK_TIME", FRESHNESS_UNPROVEN
    if unix <= 0:
        return None, None, "INVALID_BLOCK_TIME", FRESHNESS_UNPROVEN
    try:
        observed = datetime.fromtimestamp(unix, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None, None, "INVALID_BLOCK_TIME", FRESHNESS_UNPROVEN
    age = (now - observed).total_seconds()
    if age < -float(max_future_skew_seconds):
        return observed, age, "FUTURE_SLOT_TIME", FRESHNESS_PROVIDER
    if age > float(settings.paper_max_quote_age_seconds):
        return observed, age, "STALE_SLOT_TIME", FRESHNESS_PROVIDER
    return observed, age, None, FRESHNESS_PROVIDER


def _apply_block_time(
    evidence: OnChainLiquidityEvidence,
    *,
    block_time: int | None,
    now: datetime,
    settings: Settings,
) -> None:
    evidence.block_time = block_time
    observed, age, reason, basis = evaluate_slot_observation_age(
        block_time=block_time,
        now=now,
        settings=settings,
    )
    evidence.observed_at = observed
    evidence.freshness_basis = basis
    evidence.details["freshness_age_seconds"] = age
    evidence.details["slot_time_clock_skew_seconds"] = SLOT_TIME_CLOCK_SKEW_SECONDS
    evidence.details["http_retrieval_is_not_observation_time"] = True
    if reason == "MISSING_BLOCK_TIME":
        evidence.reject_reason = reason
        evidence.errors.append("getBlockTime returned no unix time for the context slot.")
        return
    if reason == "INVALID_BLOCK_TIME":
        evidence.reject_reason = reason
        evidence.errors.append("getBlockTime unix value is missing, non-positive, or unusable.")
        return
    if reason == "FUTURE_SLOT_TIME":
        evidence.reject_reason = reason
        evidence.errors.append(
            "Slot block time is after the post-RPC evaluation clock beyond permitted unix-second skew."
        )
        return
    if reason == "STALE_SLOT_TIME":
        evidence.reject_reason = reason
        evidence.errors.append(
            f"Slot block time age {age:.1f}s exceeds {settings.paper_max_quote_age_seconds:.0f}s."
        )


def _account_bytes(account: dict[str, Any]) -> bytes | None:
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
    if isinstance(data, dict) and isinstance(data.get("parsed"), dict):
        # Pool state is not jsonParsed by standard RPC; require raw bytes.
        return None
    return None


def _parsed(account: dict[str, Any]) -> dict[str, Any] | None:
    data = account.get("data")
    if not isinstance(data, dict):
        return None
    parsed = data.get("parsed")
    return parsed if isinstance(parsed, dict) else None


def _pk(raw: bytes) -> str:
    return b58encode(raw)


def _pk_bytes(value: str) -> bytes:
    return b58decode(value)


def _as_int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite():
        return None
    return amount


def _rpc_reason(exc: SolanaRpcError) -> str:
    if exc.kind == "RATE_LIMITED" or exc.status_code == 429:
        return "RPC_RATE_LIMITED"
    if exc.kind == "BUDGET_EXHAUSTED":
        return "RPC_BUDGET_EXHAUSTED"
    if exc.kind == "COOLDOWN_ACTIVE":
        return "RPC_COOLDOWN"
    if exc.kind == "TIMEOUT":
        return "RPC_TIMEOUT"
    return "RPC_ERROR"

