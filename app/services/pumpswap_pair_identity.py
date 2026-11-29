"""On-chain PumpSwap pair-identity certificates. PAPER_ONLY. Not a quote path.

Catalog `tokens.pair_address` is a lock target, not independent proof that a pool
belongs to the token. This module reuses PumpSwap pool/vault decoding from
`pumpswap_liquidity` and never invents a second layout parser.

Identity verification proves pool/mint/vault mapping at one RPC context slot.
It is not a reserve observation and does not use the 60-second market-price window.

Revalidation policy (no long-lived trust period):
- A VERIFIED certificate is current only for the exact (Solana, pool, base mint,
  WSOL quote mint) tuple recorded on that row.
- Changing the tracked pool invalidates prior certificates for that mint.
- A later append-only row supersedes earlier rows; rejected later rows do not
  resurrect an older VERIFIED row.
- Slot S does not prove identity at slot S+1. Accounts can be reassigned after S.
- getBlockTime is approximate slot unix time, not last account write.
- Missing block time is missing certificate timestamp, not a 60s quote failure.
- This module never marks a market quote executable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import is_live_production_catalog
from app.models import PaperPairIdentityEvidence, Token
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from app.services.pumpswap_liquidity import (
    COMMITMENT_CONFIRMED,
    GATO_MINT,
    GATO_POOL,
    LIQUIDITY_SOURCE,
    MIN_POOL_BYTES,
    POOL_DISCRIMINATOR,
    PUMPSWAP_PROGRAM,
    SLOT_TIME_CLOCK_SKEW_SECONDS,
    STATUS_REJECTED,
    STATUS_UNAVAILABLE,
    STATUS_VERIFIED,
    WSOL_MINT,
    Clock,
    LiquidityInspectError,
    _post_rpc_clock,
    decode_pumpswap_pool,
    parse_mint_decimals,
    parse_token_account,
)
from app.services.rpc_accounting import RpcAccounting, attach_accounting
from app.services.solana_pda import is_valid_pubkey
from app.services.solana_rpc import SolanaRpcClient, SolanaRpcError
from app.services.token_security import TOKEN_2022_PROGRAM, TOKEN_PROGRAM
from app.timeutil import as_utc, utc_now

CHAIN_SOLANA = "solana"
IDENTITY_SOURCE = "solana_rpc_pumpswap_pool_identity"
FIXTURE_SOURCE = "test_pair_identity_fixture"
EXPECTED_WSOL_DECIMALS = 9
IDENTITY_NO_MARKET_TTL = "NO_MARKET_QUOTE_TTL"
TABLE_NAME = "paper_pair_identity_evidence"

CATALOG_ONLY_PAIR_IDENTITY = "CATALOG_ONLY_PAIR_IDENTITY"
IDENTITY_NOT_CONFIGURED = "IDENTITY_NOT_CONFIGURED"
MISSING_PAIR_IDENTITY = "MISSING_PAIR_IDENTITY"
PAIR_IDENTITY_UNVERIFIED = "PAIR_IDENTITY_UNVERIFIED"
PAIR_IDENTITY_INVALIDATED = "PAIR_IDENTITY_INVALIDATED"
PAIR_IDENTITY_MISMATCH = "PAIR_IDENTITY_MISMATCH"
WRONG_CHAIN = "WRONG_CHAIN"
WRONG_TOKEN_PROGRAM = "WRONG_TOKEN_PROGRAM"
WRONG_POOL = "WRONG_POOL"
MIXED_ACCOUNT_EVIDENCE = "MIXED_ACCOUNT_EVIDENCE"

IDENTITY_NOTE = (
    "On-chain pair identity is a slot-stamped certificate that the pool program, "
    "discriminator, base mint, WSOL quote mint, and vault mapping match. It is not "
    "reserve depth, not a USD quote, and not executable fill evidence. Catalog "
    "pair_address alone is not identity proof. There is no wall-clock trust TTL; "
    "re-verify when the tracked pool changes or when a new snapshot is taken."
)


class PairIdentityError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass
class PairIdentityEvidence:
    blockchain: str
    pool_address: str
    expected_base_mint: str
    expected_quote_mint: str
    status: str
    reject_reason: str | None = None
    pool_program_owner: str | None = None
    pool_discriminator: str | None = None
    verified_base_mint: str | None = None
    verified_quote_mint: str | None = None
    base_vault_address: str | None = None
    quote_vault_address: str | None = None
    base_vault_token_program: str | None = None
    quote_vault_token_program: str | None = None
    base_vault_owner: str | None = None
    quote_vault_owner: str | None = None
    base_vault_mint: str | None = None
    quote_vault_mint: str | None = None
    base_decimals: int | None = None
    quote_decimals: int | None = None
    context_slot: int | None = None
    block_time: int | None = None
    slot_observed_at: datetime | None = None
    verified_at: datetime | None = None
    slot_time_basis: str = FRESHNESS_UNPROVEN
    evidence_source: str = IDENTITY_SOURCE
    identity_freshness_policy: str = IDENTITY_NO_MARKET_TTL
    notes: str = IDENTITY_NOTE
    errors: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    rpc_accounting: RpcAccounting | None = None
    rpc_calls: int = 0
    executable: bool = False

    def as_public(self) -> dict[str, Any]:
        return {
            "blockchain": self.blockchain,
            "pool_address": self.pool_address,
            "pool_program_owner": self.pool_program_owner,
            "pool_discriminator": self.pool_discriminator,
            "expected_base_mint": self.expected_base_mint,
            "verified_base_mint": self.verified_base_mint,
            "expected_quote_mint": self.expected_quote_mint,
            "verified_quote_mint": self.verified_quote_mint,
            "base_vault_address": self.base_vault_address,
            "quote_vault_address": self.quote_vault_address,
            "base_vault_token_program": self.base_vault_token_program,
            "quote_vault_token_program": self.quote_vault_token_program,
            "base_vault_owner": self.base_vault_owner,
            "quote_vault_owner": self.quote_vault_owner,
            "base_vault_mint": self.base_vault_mint,
            "quote_vault_mint": self.quote_vault_mint,
            "base_decimals": self.base_decimals,
            "quote_decimals": self.quote_decimals,
            "context_slot": self.context_slot,
            "block_time": self.block_time,
            "slot_observed_at": self.slot_observed_at.isoformat() if self.slot_observed_at else None,
            "verified_at": self.verified_at.isoformat() if self.verified_at else None,
            "status": self.status,
            "reject_reason": self.reject_reason,
            "slot_time_basis": self.slot_time_basis,
            "identity_freshness_policy": self.identity_freshness_policy,
            "evidence_source": self.evidence_source,
            "executable": False,
            "would_connect_to_orders": False,
            "notes": self.notes,
            "details": self.details,
        }


def _blank(
    *,
    pool_address: str,
    expected_base_mint: str,
    expected_quote_mint: str,
    now: datetime,
    status: str = STATUS_REJECTED,
) -> PairIdentityEvidence:
    return PairIdentityEvidence(
        blockchain=CHAIN_SOLANA,
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        status=status,
        verified_at=now,
        details={
            "identity_is_not_reserve_observation": True,
            "identity_is_not_market_price_freshness": True,
            "market_quote_max_age_seconds_not_applied": True,
            "catalog_pair_address_is_not_proof": True,
            "liquidity_source_distinct_from_identity": LIQUIDITY_SOURCE,
            "no_long_lived_trust_period": True,
            "assumption_slot_does_not_prove_later_slots": True,
            "get_block_time_is_not_last_account_write": True,
            "executable_quote": False,
        },
    )


def assemble_pair_identity(
    *,
    pool_address: str,
    expected_base_mint: str,
    expected_quote_mint: str = WSOL_MINT,
    expected_chain: str = CHAIN_SOLANA,
    expected_base_decimals: int | None = None,
    expected_quote_decimals: int = EXPECTED_WSOL_DECIMALS,
    pool_account: dict[str, Any] | None,
    base_vault_account: dict[str, Any] | None,
    quote_vault_account: dict[str, Any] | None,
    base_mint_account: dict[str, Any] | None,
    quote_mint_account: dict[str, Any] | None,
    context_slot: int | None,
    block_time: int | None,
    now: datetime,
    account_slots: dict[str, int] | None = None,
    settings: Settings | None = None,
) -> PairIdentityEvidence:
    """Pure identity assembly. Callers must supply one getMultipleAccounts snapshot."""

    del settings  # Identity does not use paper_max_quote_age_seconds.
    now = as_utc(now) or utc_now()
    evidence = _blank(
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        now=now,
    )
    evidence.context_slot = context_slot
    evidence.block_time = block_time
    evidence.pool_discriminator = POOL_DISCRIMINATOR.hex()
    try:
        chain = (expected_chain or "").strip().lower()
        if chain != CHAIN_SOLANA:
            raise LiquidityInspectError(WRONG_CHAIN, f"Chain {expected_chain!r} is not solana.")
        if not is_valid_pubkey(pool_address) or not is_valid_pubkey(expected_base_mint):
            raise LiquidityInspectError("INVALID_POOL", "Pool or mint pubkey is invalid.")
        if expected_quote_mint != WSOL_MINT:
            raise LiquidityInspectError(
                "WRONG_TOKEN_MINT",
                f"Expected quote mint {expected_quote_mint} is not WSOL.",
            )
        if account_slots:
            unique = {int(value) for value in account_slots.values()}
            if len(unique) > 1:
                raise LiquidityInspectError(
                    "INCONSISTENT_SLOTS",
                    "Identity accounts were read from mixed slots.",
                )
            if context_slot is not None and unique and context_slot not in unique:
                raise LiquidityInspectError(
                    "INCONSISTENT_SLOTS",
                    "Account slots do not match the shared RPC context slot.",
                )
        if context_slot is None:
            raise LiquidityInspectError("MISSING_CONTEXT_SLOT", "getMultipleAccounts omitted context.slot.")
        present = [
            pool_account is not None,
            base_vault_account is not None,
            quote_vault_account is not None,
            base_mint_account is not None,
            quote_mint_account is not None,
        ]
        if any(present) and not all(present):
            raise LiquidityInspectError(
                MIXED_ACCOUNT_EVIDENCE,
                "Identity requires pool, both vaults, and both mints from one snapshot.",
            )
        if pool_account is None:
            raise LiquidityInspectError("MISSING_ACCOUNT", "Pool account was not found.")
        decoded = decode_pumpswap_pool(pool_account, pool_address)
        evidence.pool_program_owner = decoded.program_id
        evidence.verified_base_mint = decoded.base_mint
        evidence.verified_quote_mint = decoded.quote_mint
        evidence.base_vault_address = decoded.pool_base_token_account
        evidence.quote_vault_address = decoded.pool_quote_token_account
        if decoded.program_id != PUMPSWAP_PROGRAM:
            raise LiquidityInspectError("WRONG_PROGRAM", "Pool owner is not PumpSwap.")
        if decoded.pool_address != pool_address:
            raise LiquidityInspectError(WRONG_POOL, "Decoded pool address does not match the requested pool.")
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
        if base_vault_account is None or quote_vault_account is None:
            raise LiquidityInspectError("MISSING_ACCOUNT", "A pool vault account was not found.")
        if base_mint_account is None or quote_mint_account is None:
            raise LiquidityInspectError("MISSING_ACCOUNT", "A mint account was not found.")
        _require_token_program(base_vault_account, "base vault")
        _require_token_program(quote_vault_account, "quote vault")
        base_decimals, base_program = parse_mint_decimals(base_mint_account)
        quote_decimals, quote_program = parse_mint_decimals(quote_mint_account)
        evidence.base_decimals = base_decimals
        evidence.quote_decimals = quote_decimals
        if expected_base_decimals is not None and base_decimals != expected_base_decimals:
            raise LiquidityInspectError(
                "INVALID_TOKEN_DECIMALS",
                f"Base mint decimals {base_decimals} != expected {expected_base_decimals}.",
            )
        if quote_decimals != expected_quote_decimals:
            raise LiquidityInspectError(
                "INVALID_TOKEN_DECIMALS",
                f"Quote mint decimals {quote_decimals} != expected {expected_quote_decimals}.",
            )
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
            raise LiquidityInspectError(WRONG_TOKEN_PROGRAM, "Vault token program does not match mint owner.")
        evidence.base_vault_token_program = base_vault.token_program
        evidence.quote_vault_token_program = quote_vault.token_program
        evidence.base_vault_owner = base_vault.owner
        evidence.quote_vault_owner = quote_vault.owner
        evidence.base_vault_mint = base_vault.mint
        evidence.quote_vault_mint = quote_vault.mint
        evidence.details["base_token_standard"] = base_vault.token_standard
        evidence.details["quote_token_standard"] = quote_vault.token_standard
        evidence.details["reserves_are_not_required_for_identity"] = True
        evidence.details["min_pool_bytes"] = MIN_POOL_BYTES
        _apply_identity_slot_time(evidence, block_time=block_time, now=now)
        if evidence.reject_reason:
            evidence.status = STATUS_REJECTED
            return evidence
        evidence.status = STATUS_VERIFIED
        return evidence
    except LiquidityInspectError as exc:
        evidence.status = STATUS_REJECTED
        evidence.reject_reason = exc.reason
        evidence.errors.append(str(exc))
        evidence.notes = f"{IDENTITY_NOTE} {exc}"
        return evidence


def _require_token_program(account: dict[str, Any], label: str) -> None:
    program = str(account.get("owner") or "")
    if program not in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM}:
        raise LiquidityInspectError(
            WRONG_TOKEN_PROGRAM,
            f"{label} owner {program} is not an SPL token program.",
        )


def _apply_identity_slot_time(
    evidence: PairIdentityEvidence,
    *,
    block_time: int | None,
    now: datetime,
) -> None:
    evidence.block_time = block_time
    evidence.details["slot_time_clock_skew_seconds"] = SLOT_TIME_CLOCK_SKEW_SECONDS
    evidence.details["identity_ignores_paper_max_quote_age_seconds"] = True
    if block_time is None:
        evidence.slot_time_basis = FRESHNESS_UNPROVEN
        evidence.slot_observed_at = None
        evidence.reject_reason = "MISSING_BLOCK_TIME"
        evidence.errors.append("getBlockTime returned no unix time; identity is not timestamped.")
        return
    try:
        unix = int(block_time)
    except (TypeError, ValueError):
        evidence.slot_time_basis = FRESHNESS_UNPROVEN
        evidence.reject_reason = "INVALID_BLOCK_TIME"
        evidence.errors.append("getBlockTime unix value is unusable.")
        return
    if unix <= 0:
        evidence.slot_time_basis = FRESHNESS_UNPROVEN
        evidence.reject_reason = "INVALID_BLOCK_TIME"
        evidence.errors.append("getBlockTime unix value is non-positive.")
        return
    try:
        observed = datetime.fromtimestamp(unix, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        evidence.slot_time_basis = FRESHNESS_UNPROVEN
        evidence.reject_reason = "INVALID_BLOCK_TIME"
        evidence.errors.append("getBlockTime unix value cannot become a UTC timestamp.")
        return
    age = (now - observed).total_seconds()
    evidence.details["identity_slot_age_seconds"] = age
    if age < -float(SLOT_TIME_CLOCK_SKEW_SECONDS):
        evidence.slot_observed_at = observed
        evidence.slot_time_basis = FRESHNESS_PROVIDER
        evidence.reject_reason = "FUTURE_SLOT_TIME"
        evidence.errors.append("Slot block time is after the verification clock beyond unix-second skew.")
        return
    evidence.slot_observed_at = observed
    evidence.slot_time_basis = FRESHNESS_PROVIDER


async def inspect_pumpswap_pair_identity(
    rpc: SolanaRpcClient,
    *,
    pool_address: str = GATO_POOL,
    expected_base_mint: str = GATO_MINT,
    expected_quote_mint: str = WSOL_MINT,
    expected_chain: str = CHAIN_SOLANA,
    expected_base_decimals: int | None = 6,
    settings: Settings | None = None,
    now: datetime | None = None,
    commitment: str = COMMITMENT_CONFIRMED,
    clock: Clock | None = None,
) -> PairIdentityEvidence:
    """Mockable RPC identity inspect. Does not place orders or write quotes."""

    settings = settings or get_settings()
    tick = clock or utc_now
    started = tick()
    evidence = _blank(
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        now=started,
        status=STATUS_UNAVAILABLE,
    )
    start = rpc.accounting.copy()
    result = evidence
    try:
        if rpc.cooldown_active():
            evidence.reject_reason = "RPC_COOLDOWN"
            evidence.errors.append("Solana RPC cooldown is active. No HTTP request was sent.")
            return evidence
        first = await rpc.get_multiple_accounts(
            [pool_address],
            encoding="jsonParsed",
            commitment=commitment,
        )
        if not first.value or first.value[0] is None:
            evidence.status = STATUS_REJECTED
            evidence.reject_reason = "MISSING_ACCOUNT"
            evidence.errors.append("Pool account was not found.")
            return evidence
        try:
            decoded = decode_pumpswap_pool(first.value[0], pool_address)
        except LiquidityInspectError as exc:
            evidence.status = STATUS_REJECTED
            evidence.reject_reason = exc.reason
            evidence.errors.append(str(exc))
            return evidence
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
        block_time: int | None = None
        if snapshot.slot is not None:
            time_call = await rpc.get_block_time(snapshot.slot)
            raw_time = time_call.result
            if raw_time is not None:
                try:
                    block_time = int(raw_time)
                except (TypeError, ValueError):
                    block_time = None
        validate_at = _post_rpc_clock(now, tick)
        assembled = assemble_pair_identity(
            pool_address=pool_address,
            expected_base_mint=expected_base_mint,
            expected_quote_mint=expected_quote_mint,
            expected_chain=expected_chain,
            expected_base_decimals=expected_base_decimals,
            pool_account=accounts[0],
            base_vault_account=accounts[1],
            quote_vault_account=accounts[2],
            base_mint_account=accounts[3],
            quote_mint_account=accounts[4],
            context_slot=snapshot.slot,
            block_time=block_time,
            now=validate_at,
            settings=settings,
        )
        assembled.details["discovery_slot"] = first.slot
        assembled.details["snapshot_slot"] = snapshot.slot
        assembled.details["verification_clock_is_post_rpc"] = True
        assembled.verified_at = validate_at
        result = assembled
        return assembled
    except SolanaRpcError as exc:
        evidence.status = STATUS_UNAVAILABLE
        evidence.reject_reason = "PROVIDER_UNAVAILABLE"
        evidence.errors.append(str(exc))
        result = evidence
        return evidence
    finally:
        attach_accounting(result, rpc.accounting.delta(start), rpc.last_attempt_at or started)


_IDENTITY_TABLE_CACHE: dict[int, bool] = {}


def identity_table_exists(session: Session) -> bool:
    bind = session.get_bind()
    if bind is None:
        return False
    key = id(bind)
    cached = _IDENTITY_TABLE_CACHE.get(key)
    if cached is not None:
        return cached
    exists = bool(sa_inspect(bind).has_table(TABLE_NAME))
    _IDENTITY_TABLE_CACHE[key] = exists
    return exists


def latest_pair_identity(session: Session, mint: str) -> PaperPairIdentityEvidence | None:
    if not identity_table_exists(session):
        return None
    return session.scalar(
        select(PaperPairIdentityEvidence)
        .where(PaperPairIdentityEvidence.mint_address == mint)
        .order_by(PaperPairIdentityEvidence.ingested_at.desc(), PaperPairIdentityEvidence.id.desc())
        .limit(1)
    )


def require_current_pair_identity(session: Session, token: Token) -> PaperPairIdentityEvidence:
    """Fail closed. Catalog pair_address is never sufficient proof."""

    chain = (token.chain or "").strip().lower()
    if chain and chain != CHAIN_SOLANA:
        raise PairIdentityError(WRONG_CHAIN, "Token chain is not solana.")
    tracked = (token.pair_address or "").strip()
    mint = (token.token_address or "").strip()
    if not tracked or not mint:
        raise PairIdentityError(
            CATALOG_ONLY_PAIR_IDENTITY,
            "Catalog has no tracked pool to bind an on-chain identity certificate.",
        )
    if not identity_table_exists(session):
        raise PairIdentityError(
            IDENTITY_NOT_CONFIGURED,
            "Pair identity table is not configured. Catalog pair_address is not proof.",
        )
    row = latest_pair_identity(session, mint)
    if row is None:
        raise PairIdentityError(
            CATALOG_ONLY_PAIR_IDENTITY,
            "No on-chain pair-identity certificate exists. Catalog pair_address is not proof.",
        )
    if (row.pool_address or "").strip() != tracked:
        raise PairIdentityError(
            PAIR_IDENTITY_INVALIDATED,
            "Stored identity pool is not the current tracked pool. Prior certificates stay historical.",
        )
    if row.status != STATUS_VERIFIED:
        raise PairIdentityError(
            PAIR_IDENTITY_UNVERIFIED,
            f"Latest identity certificate is {row.status}/{row.reject_reason or 'unverified'}.",
        )
    if (row.expected_base_mint or "").strip() != mint or (row.verified_base_mint or "").strip() != mint:
        raise PairIdentityError(PAIR_IDENTITY_MISMATCH, "Identity certificate base mint does not match the token.")
    if (row.expected_quote_mint or "").strip() != WSOL_MINT or (row.verified_quote_mint or "").strip() != WSOL_MINT:
        raise PairIdentityError(PAIR_IDENTITY_MISMATCH, "Identity certificate quote mint is not WSOL.")
    if (row.chain or "").strip().lower() != CHAIN_SOLANA:
        raise PairIdentityError(WRONG_CHAIN, "Identity certificate chain is not solana.")
    return row


def persist_pair_identity(
    session: Session,
    evidence: PairIdentityEvidence,
    *,
    token: Token | None = None,
    ingested_at: datetime | None = None,
) -> PaperPairIdentityEvidence:
    settings = get_settings()
    if is_live_production_catalog(settings.database_url):
        raise PairIdentityError(
            "PROTECTED_CATALOG",
            "Pair identity persistence refuses the live production catalog.",
        )
    if not identity_table_exists(session):
        raise PairIdentityError(
            "MISSING_TABLE",
            "paper_pair_identity_evidence is not on this database.",
        )
    ingested = as_utc(ingested_at) or utc_now()
    mint = evidence.expected_base_mint
    previous = latest_pair_identity(session, mint)
    details = dict(evidence.details or {})
    details["executable_quote"] = False
    details["would_connect_to_orders"] = False
    row = PaperPairIdentityEvidence(
        token_id=token.id if token is not None else None,
        mint_address=mint,
        pool_address=evidence.pool_address,
        chain=evidence.blockchain,
        program_id=evidence.pool_program_owner,
        pool_discriminator=evidence.pool_discriminator,
        expected_base_mint=evidence.expected_base_mint,
        verified_base_mint=evidence.verified_base_mint,
        expected_quote_mint=evidence.expected_quote_mint,
        verified_quote_mint=evidence.verified_quote_mint,
        base_vault=evidence.base_vault_address,
        quote_vault=evidence.quote_vault_address,
        base_vault_token_program=evidence.base_vault_token_program,
        quote_vault_token_program=evidence.quote_vault_token_program,
        base_vault_owner=evidence.base_vault_owner,
        quote_vault_owner=evidence.quote_vault_owner,
        base_vault_mint=evidence.base_vault_mint,
        quote_vault_mint=evidence.quote_vault_mint,
        base_decimals=evidence.base_decimals,
        quote_decimals=evidence.quote_decimals,
        context_slot=evidence.context_slot,
        block_time=evidence.block_time,
        slot_observed_at=as_utc(evidence.slot_observed_at),
        verified_at=as_utc(evidence.verified_at) or ingested,
        status=evidence.status,
        reject_reason=evidence.reject_reason,
        evidence_source=evidence.evidence_source,
        slot_time_basis=evidence.slot_time_basis,
        identity_freshness_policy=evidence.identity_freshness_policy,
        previous_evidence_id=previous.id if previous is not None else None,
        notes=evidence.notes,
        details_json=json.dumps(details, default=str),
        ingested_at=ingested,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def seed_verified_pair_identity(
    session: Session,
    token: Token,
    *,
    now: datetime | None = None,
    context_slot: int = 1,
) -> PaperPairIdentityEvidence | None:
    """Test-book helper so existing fills still fail closed on catalog-only identity."""

    tracked = (token.pair_address or "").strip()
    mint = (token.token_address or "").strip()
    if not tracked or not mint:
        return None
    if not identity_table_exists(session):
        return None
    now = as_utc(now) or utc_now()
    evidence = PairIdentityEvidence(
        blockchain=CHAIN_SOLANA,
        pool_address=tracked,
        expected_base_mint=mint,
        expected_quote_mint=WSOL_MINT,
        verified_base_mint=mint,
        verified_quote_mint=WSOL_MINT,
        pool_program_owner=PUMPSWAP_PROGRAM,
        pool_discriminator=POOL_DISCRIMINATOR.hex(),
        status=STATUS_VERIFIED,
        context_slot=context_slot,
        block_time=int(now.timestamp()) - 5,
        slot_observed_at=now,
        verified_at=now,
        slot_time_basis=FRESHNESS_PROVIDER,
        evidence_source=FIXTURE_SOURCE,
        notes=(
            "Test fixture identity certificate. Not a live RPC proof. "
            "Does not mark a market quote executable."
        ),
        details={
            "test_fixture": True,
            "executable_quote": False,
            "catalog_pair_address_is_not_proof": True,
        },
    )
    return persist_pair_identity(session, evidence, token=token, ingested_at=now)


def inspect_pair_identity(
    session: Session,
    mint: str,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Read-only identity certificates. Never writes, fetches, or marks quotes executable."""

    mint = mint.strip()
    if not is_valid_pubkey(mint):
        raise PairIdentityError("INVALID_MINT", "mint must be a valid Solana public key.")
    note = (
        "Read-only PumpSwap pair-identity certificates. A stored VERIFIED row is "
        "historical slot evidence, not a live on-chain guarantee. GET does not write, "
        "does not call Solana RPC, and does not mark quotes executable. "
        "Catalog pair_address is not identity proof. The identity gate uses only the "
        "latest certificate; older VERIFIED rows are never selected as a fallback."
    )
    bind = session.get_bind()
    has_tokens = bool(bind is not None and sa_inspect(bind).has_table("tokens"))
    token = None
    if has_tokens:
        token = session.scalar(select(Token).where(Token.token_address == mint).limit(1))
    tracked = (token.pair_address or "").strip() if token is not None else None
    empty = {
        "mint_address": mint,
        "configured": False,
        "status": IDENTITY_NOT_CONFIGURED,
        "tracked_pool_address": tracked,
        "latest": None,
        "history": [],
        "count": 0,
        "identity_gate_accepts": False,
        "identity_gate_reason": IDENTITY_NOT_CONFIGURED,
        "executable": False,
        "quote_loader_source": False,
        "external_request": False,
        "wrote_database": False,
        "live_guarantee": False,
        "note": note,
    }
    if not identity_table_exists(session):
        return empty
    rows = list(
        session.scalars(
            select(PaperPairIdentityEvidence)
            .where(PaperPairIdentityEvidence.mint_address == mint)
            .order_by(PaperPairIdentityEvidence.ingested_at.desc(), PaperPairIdentityEvidence.id.desc())
            .limit(limit)
        ).all()
    )
    latest_id = rows[0].id if rows else None
    gate_ok = False
    gate_reason = CATALOG_ONLY_PAIR_IDENTITY if token is not None else "UNKNOWN_TOKEN"
    if token is not None:
        try:
            require_current_pair_identity(session, token)
            gate_ok = True
            gate_reason = None
        except PairIdentityError as exc:
            gate_ok = False
            gate_reason = exc.reason
    presented = [
        present_pair_identity(
            row,
            token=token,
            latest_id=latest_id,
            identity_gate_accepts=gate_ok and row.id == latest_id,
        )
        for row in rows
    ]
    latest = presented[0] if presented else None
    return {
        "mint_address": mint,
        "configured": True,
        "status": "CONFIGURED" if rows else "NO_CERTIFICATE",
        "tracked_pool_address": tracked,
        "latest": latest,
        "history": presented,
        "count": len(presented),
        "identity_gate_accepts": gate_ok,
        "identity_gate_reason": gate_reason,
        "executable": False,
        "quote_loader_source": False,
        "external_request": False,
        "wrote_database": False,
        "live_guarantee": False,
        "note": note,
    }


def present_pair_identity(
    row: PaperPairIdentityEvidence,
    *,
    token: Token | None,
    latest_id: int | None,
    identity_gate_accepts: bool,
) -> dict[str, Any]:
    tracked = (token.pair_address or "").strip() if token is not None else None
    pool = (row.pool_address or "").strip()
    superseded = latest_id is not None and row.id != latest_id
    verified_at = as_utc(row.verified_at)
    ingested = as_utc(row.ingested_at)
    slot_observed = as_utc(row.slot_observed_at)
    return {
        "id": row.id,
        "token_id": row.token_id,
        "mint_address": row.mint_address,
        "pool_address": pool,
        "tracked_pool_address": tracked,
        "matches_tracked_pool": bool(tracked and pool == tracked),
        "superseded": superseded,
        "identity_gate_accepts": bool(identity_gate_accepts) and not superseded,
        "live_guarantee": False,
        "chain": row.chain,
        "program_id": row.program_id,
        "pool_discriminator": row.pool_discriminator,
        "expected_base_mint": row.expected_base_mint,
        "verified_base_mint": row.verified_base_mint,
        "expected_quote_mint": row.expected_quote_mint,
        "verified_quote_mint": row.verified_quote_mint,
        "base_vault": row.base_vault,
        "quote_vault": row.quote_vault,
        "base_vault_token_program": row.base_vault_token_program,
        "quote_vault_token_program": row.quote_vault_token_program,
        "base_vault_owner": row.base_vault_owner,
        "quote_vault_owner": row.quote_vault_owner,
        "base_vault_mint": row.base_vault_mint,
        "quote_vault_mint": row.quote_vault_mint,
        "base_decimals": row.base_decimals,
        "quote_decimals": row.quote_decimals,
        "context_slot": row.context_slot,
        "block_time": row.block_time,
        "slot_observed_at": slot_observed.isoformat() if slot_observed else None,
        "verified_at": verified_at.isoformat() if verified_at else None,
        "ingested_at": ingested.isoformat() if ingested else None,
        "stored_status": row.status,
        "reject_reason": row.reject_reason,
        "evidence_source": row.evidence_source,
        "slot_time_basis": row.slot_time_basis,
        "identity_freshness_policy": row.identity_freshness_policy,
        "previous_evidence_id": row.previous_evidence_id,
        "executable": False,
        "notes": row.notes,
    }
