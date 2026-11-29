"""Verified on-chain observation composition. PAPER_ONLY. Never an executable quote.

Identity evidence, reserve evidence, price evidence, and execution assumptions
are tracked separately. A historical pair-identity certificate is not a current
execution guarantee. Local retrieval time is never observation time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.config import Settings, get_settings
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    STATUS_VERIFIED as RESERVES_VERIFIED,
    WSOL_MINT,
    OnChainLiquidityEvidence,
    evaluate_slot_observation_age,
)
from app.services.pumpswap_pair_identity import (
    IDENTITY_NO_MARKET_TTL,
    STATUS_VERIFIED as IDENTITY_VERIFIED,
    PairIdentityEvidence,
)
from app.timeutil import as_utc, utc_now

STATUS_VERIFIED = "VERIFIED"
STATUS_REJECTED = "REJECTED"
CROSS_SLOT_UNVALIDATED = "CROSS_SLOT_UNVALIDATED"
IDENTITY_NOT_CURRENT = "IDENTITY_NOT_CURRENT"
UNKNOWN_POOL_IDENTITY = "UNKNOWN_POOL_IDENTITY"


@dataclass
class VerifiedOnChainObservation:
    token_mint: str
    tracked_pool: str
    pool_program_id: str | None
    base_vault: str | None
    quote_vault: str | None
    base_reserve_raw: Decimal | None
    quote_reserve_raw: Decimal | None
    base_ui_amount: Decimal | None
    quote_ui_amount: Decimal | None
    base_decimals: int | None
    quote_decimals: int | None
    observation_slot: int | None
    slot_block_time: int | None
    slot_observed_at: datetime | None
    retrieved_at: datetime | None
    identity_certificate_ref: str | None
    identity_certificate_slot: int | None
    identity_status: str | None
    reserve_status: str | None
    verification_status: str
    reject_reasons: list[str] = field(default_factory=list)
    identity_evidence: dict[str, Any] = field(default_factory=dict)
    reserve_evidence: dict[str, Any] = field(default_factory=dict)
    price_evidence: dict[str, Any] = field(default_factory=dict)
    execution_assumptions: dict[str, Any] = field(default_factory=dict)
    identity_matches_observation_slot: bool = False
    identity_is_current_execution_guarantee: bool = False
    freshness_basis: str = FRESHNESS_UNPROVEN
    executable_quote: bool = False
    details: dict[str, Any] = field(default_factory=dict)


def compose_onchain_observation(
    *,
    identity: PairIdentityEvidence | None,
    reserves: OnChainLiquidityEvidence | None,
    expected_mint: str = GATO_MINT,
    expected_pool: str = GATO_POOL,
    expected_program: str = PUMPSWAP_PROGRAM,
    expected_quote_mint: str = WSOL_MINT,
    settings: Settings | None = None,
    now: datetime | None = None,
    allow_cross_slot: bool = False,
    identity_certificate_ref: str | None = None,
) -> VerifiedOnChainObservation:
    """Compose identity + reserves. Does not call RPC, HTTP, or paper execution."""

    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    window = float(settings.paper_max_quote_age_seconds)
    obs = VerifiedOnChainObservation(
        token_mint=expected_mint,
        tracked_pool=expected_pool,
        pool_program_id=None,
        base_vault=None,
        quote_vault=None,
        base_reserve_raw=None,
        quote_reserve_raw=None,
        base_ui_amount=None,
        quote_ui_amount=None,
        base_decimals=None,
        quote_decimals=None,
        observation_slot=None,
        slot_block_time=None,
        slot_observed_at=None,
        retrieved_at=as_utc(reserves.retrieved_at) if reserves is not None else None,
        identity_certificate_ref=identity_certificate_ref,
        identity_certificate_slot=identity.context_slot if identity is not None else None,
        identity_status=identity.status if identity is not None else None,
        reserve_status=reserves.status if reserves is not None else None,
        verification_status=STATUS_REJECTED,
        price_evidence={
            "present": False,
            "note": "This model does not invent USD price. Price stays a separate evidence class.",
        },
        execution_assumptions={
            "historical_identity_is_not_execution_guarantee": True,
            "retrieval_time_is_not_observation_time": True,
            "get_block_time_is_not_last_account_write": True,
            "paper_max_quote_age_seconds": window,
            "would_connect_to_orders": False,
            "executable_quote": False,
        },
        details={
            "allow_cross_slot": allow_cross_slot,
            "identity_freshness_policy": IDENTITY_NO_MARKET_TTL,
        },
    )
    reasons: list[str] = []

    if identity is None or identity.status != IDENTITY_VERIFIED:
        reasons.append((identity.reject_reason if identity is not None else None) or UNKNOWN_POOL_IDENTITY)
    else:
        obs.identity_evidence = {
            "status": identity.status,
            "pool_address": identity.pool_address,
            "program_id": identity.pool_program_owner,
            "verified_base_mint": identity.verified_base_mint,
            "verified_quote_mint": identity.verified_quote_mint,
            "base_vault": identity.base_vault_address,
            "quote_vault": identity.quote_vault_address,
            "context_slot": identity.context_slot,
            "block_time": identity.block_time,
            "slot_observed_at": identity.slot_observed_at.isoformat() if identity.slot_observed_at else None,
            "historical_only": True,
        }
        if identity.pool_address != expected_pool:
            reasons.append("WRONG_POOL")
        if identity.verified_base_mint != expected_mint or identity.expected_base_mint != expected_mint:
            reasons.append("WRONG_TOKEN_MINT")
        if identity.verified_quote_mint != expected_quote_mint:
            reasons.append("WRONG_TOKEN_MINT")
        if identity.pool_program_owner != expected_program:
            reasons.append("WRONG_PROGRAM")
        if identity.slot_observed_at is None or identity.block_time is None:
            reasons.append("MISSING_BLOCK_TIME")
        if identity.base_decimals is None or identity.quote_decimals is None:
            reasons.append("INVALID_TOKEN_DECIMALS")
        obs.pool_program_id = identity.pool_program_owner
        obs.base_vault = identity.base_vault_address
        obs.quote_vault = identity.quote_vault_address
        obs.base_decimals = identity.base_decimals
        obs.quote_decimals = identity.quote_decimals

    if reserves is None:
        reasons.append("MISSING_RESERVES")
    elif reserves.status != RESERVES_VERIFIED:
        reasons.append(reserves.reject_reason or "RESERVES_REJECTED")
        obs.reserve_evidence = {
            "status": reserves.status,
            "reject_reason": reserves.reject_reason,
            "context_slot": reserves.context_slot,
            "retrieved_at": reserves.retrieved_at.isoformat() if reserves.retrieved_at else None,
            "liquidity_usd": str(reserves.liquidity_usd) if reserves.liquidity_usd is not None else None,
        }
        if reserves.reject_reason == "MISSING_LIQUIDITY":
            obs.details["missing_liquidity_stays_null"] = True
    else:
        obs.reserve_evidence = {
            "status": reserves.status,
            "pool_address": reserves.pool_address,
            "context_slot": reserves.context_slot,
            "block_time": reserves.block_time,
            "observed_at": reserves.observed_at.isoformat() if reserves.observed_at else None,
            "freshness_basis": reserves.freshness_basis,
            "retrieved_at": reserves.retrieved_at.isoformat() if reserves.retrieved_at else None,
            "liquidity_usd": str(reserves.liquidity_usd) if reserves.liquidity_usd is not None else None,
            "liquidity_usd_is_not_zero_when_missing": reserves.liquidity_usd is None,
        }
        if reserves.pool_address != expected_pool:
            reasons.append("WRONG_POOL")
        if reserves.base_mint != expected_mint or reserves.quote_mint != expected_quote_mint:
            reasons.append("WRONG_TOKEN_MINT")
        if reserves.program_id not in {None, expected_program} and reserves.program_id != expected_program:
            reasons.append("WRONG_PROGRAM")
        if reserves.base_decimals is None or reserves.quote_decimals is None:
            reasons.append("INVALID_TOKEN_DECIMALS")
        if reserves.base_amount_raw is None or reserves.quote_amount_raw is None:
            reasons.append("MISSING_LIQUIDITY")
        observed, _age, freshness_reason, basis = evaluate_slot_observation_age(
            block_time=reserves.block_time,
            now=now,
            settings=settings,
        )
        obs.slot_observed_at = observed
        obs.freshness_basis = basis
        obs.observation_slot = reserves.context_slot
        obs.slot_block_time = reserves.block_time
        obs.base_reserve_raw = reserves.base_amount_raw
        obs.quote_reserve_raw = reserves.quote_amount_raw
        obs.base_ui_amount = reserves.base_ui_amount
        obs.quote_ui_amount = reserves.quote_ui_amount
        obs.retrieved_at = as_utc(reserves.retrieved_at) or obs.retrieved_at
        if freshness_reason:
            reasons.append(freshness_reason)
        if identity is not None and identity.base_vault_address and reserves.base_vault:
            if identity.base_vault_address != reserves.base_vault or identity.quote_vault_address != reserves.quote_vault:
                reasons.append("WRONG_VAULT_OWNER")
        if identity is not None and identity.context_slot is not None and reserves.context_slot is not None:
            if identity.context_slot == reserves.context_slot:
                obs.identity_matches_observation_slot = True
            elif allow_cross_slot:
                obs.details["cross_slot_explicitly_validated"] = True
                obs.identity_matches_observation_slot = False
                reasons.append(IDENTITY_NOT_CURRENT)
            else:
                reasons.append(CROSS_SLOT_UNVALIDATED)
                reasons.append(IDENTITY_NOT_CURRENT)

    obs.reject_reasons = list(dict.fromkeys(reason for reason in reasons if reason))
    obs.identity_is_current_execution_guarantee = False
    obs.executable_quote = False
    obs.execution_assumptions["identity_matches_observation_slot"] = obs.identity_matches_observation_slot
    if not obs.reject_reasons and obs.identity_matches_observation_slot and obs.freshness_basis == FRESHNESS_PROVIDER:
        obs.verification_status = STATUS_VERIFIED
    else:
        obs.verification_status = STATUS_REJECTED
        if not obs.reject_reasons:
            obs.reject_reasons.append(IDENTITY_NOT_CURRENT)
    return obs
