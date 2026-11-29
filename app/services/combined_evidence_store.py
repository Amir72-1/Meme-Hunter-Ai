"""Append-only persistence and read-only inspection of combined quote evidence.

Rows live in paper_combined_evidence, not paper_market_quotes. The paper quote
loader cannot select them. GET inspection never writes and never calls providers.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import PaperCombinedEvidence, Token
from app.services.combined_quote_evidence import CombinedQuoteEvidence, COMBINED_SOURCE
from app.services.paper_quote_service import FRESHNESS_PROVIDER
from app.services.pumpswap_liquidity import SLOT_TIME_CLOCK_SKEW_SECONDS
from app.services.solana_pda import is_valid_pubkey
from app.timeutil import as_utc, utc_now

COMPONENT_FRESH = "FRESH"
COMPONENT_STALE = "STALE"
COMPONENT_MISSING = "MISSING_TIMESTAMP"
COMPONENT_FUTURE = "FUTURE_TIMESTAMP"
COMPONENT_UNPROVEN = "UNPROVEN"


class CombinedEvidenceStoreError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def persist_combined_evidence(
    session: Session,
    evidence: CombinedQuoteEvidence,
    *,
    ingested_at: datetime | None = None,
    token_id: int | None = None,
) -> PaperCombinedEvidence:
    """Insert one evidence row. Never updates earlier rows. Never marks executable."""

    mint = (evidence.expected_base_mint or "").strip()
    pool = (evidence.expected_pool or "").strip()
    if not is_valid_pubkey(mint) or not is_valid_pubkey(pool):
        raise CombinedEvidenceStoreError(
            "INVALID_IDENTITY",
            "Combined evidence is stored only with valid mint and tracked pool identities.",
        )
    ingested = as_utc(ingested_at) or utc_now()
    if token_id is None:
        token = session.scalar(select(Token).where(Token.token_address == mint).limit(1))
        token_id = token.id if token is not None else None
    previous = session.scalar(
        select(PaperCombinedEvidence)
        .where(PaperCombinedEvidence.mint_address == mint)
        .order_by(PaperCombinedEvidence.ingested_at.desc(), PaperCombinedEvidence.id.desc())
        .limit(1)
    )
    details = dict(evidence.details or {})
    details["executable_quote"] = False
    details["would_connect_to_orders"] = False
    details["liquidity_usd_invented"] = False
    details["ingestion_is_not_observation_time"] = True
    row = PaperCombinedEvidence(
        token_id=token_id,
        mint_address=mint,
        pool_address=pool,
        evidence_source=evidence.evidence_source or COMBINED_SOURCE,
        status=evidence.status,
        reject_reason=evidence.reject_reason,
        executable=0,
        price_source=evidence.price_source,
        price_usd=_dec_text(evidence.price_usd),
        price_observed_at=as_utc(evidence.trade_observed_at),
        price_freshness_basis=evidence.price_freshness_basis,
        tx_signature=evidence.tx_signature,
        trade_block_number=evidence.trade_block_number,
        reserve_source=evidence.liquidity_source,
        reserve_snapshot_slot=evidence.reserve_snapshot_slot,
        reserve_block_time=evidence.reserve_block_time,
        reserve_observed_at=as_utc(evidence.reserve_observed_at),
        liquidity_freshness_basis=evidence.liquidity_freshness_basis,
        base_mint=evidence.base_mint,
        quote_mint=evidence.quote_mint,
        base_amount_raw=_dec_text(evidence.base_amount_raw),
        quote_amount_raw=_dec_text(evidence.quote_amount_raw),
        base_ui_amount=_dec_text(evidence.base_ui_amount),
        quote_ui_amount=_dec_text(evidence.quote_ui_amount),
        base_decimals=evidence.base_decimals,
        quote_decimals=evidence.quote_decimals,
        liquidity_usd=None,
        ingested_at=ingested,
        previous_evidence_id=previous.id if previous is not None else None,
        notes=evidence.notes,
        details_json=json.dumps(details, default=str),
        missing_for_fill_model_json=json.dumps(list(evidence.missing_for_fill_model)),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def inspect_combined_evidence(
    session: Session,
    mint: str,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Read stored rows and recompute current freshness. Does not write or fetch."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    mint = mint.strip()
    if not is_valid_pubkey(mint):
        raise CombinedEvidenceStoreError("INVALID_MINT", "mint must be a valid Solana public key.")
    window = float(settings.paper_max_quote_age_seconds)
    rows = list(
        session.scalars(
            select(PaperCombinedEvidence)
            .where(PaperCombinedEvidence.mint_address == mint)
            .order_by(PaperCombinedEvidence.ingested_at.desc(), PaperCombinedEvidence.id.desc())
            .limit(limit)
        ).all()
    )
    presented = [present_combined_evidence(row, now=now, settings=settings) for row in rows]
    latest = presented[0] if presented else None
    return {
        "mint_address": mint,
        "latest": latest,
        "history": presented,
        "count": len(presented),
        "executable": False,
        "quote_loader_source": False,
        "external_request": False,
        "wrote_database": False,
        "max_quote_age_seconds": window,
        "note": (
            "Append-only combined Gecko trade + PumpSwap reserve evidence. "
            "Not a paper_market_quotes row. executable is always false. "
            "GET does not write and does not call GeckoTerminal, DexScreener, or Solana RPC. "
            "Ingestion time is not an observation timestamp. "
            f"Each component is currently fresh only when its own provider timestamp is within {window:.0f}s."
        ),
    }


def present_combined_evidence(
    row: PaperCombinedEvidence,
    *,
    now: datetime,
    settings: Settings,
) -> dict[str, Any]:
    window = float(settings.paper_max_quote_age_seconds)
    price_observed = as_utc(row.price_observed_at)
    reserve_observed = as_utc(row.reserve_observed_at)
    ingested = as_utc(row.ingested_at)
    price_age, price_status = _component_status(
        price_observed,
        now,
        window,
        basis=row.price_freshness_basis,
        future_skew_seconds=0.0,
    )
    reserve_age, reserve_status = _component_status(
        reserve_observed,
        now,
        window,
        basis=row.liquidity_freshness_basis,
        future_skew_seconds=SLOT_TIME_CLOCK_SKEW_SECONDS,
    )
    currently_fresh = (
        row.status == "VERIFIED"
        and price_status == COMPONENT_FRESH
        and reserve_status == COMPONENT_FRESH
    )
    return {
        "id": row.id,
        "token_id": row.token_id,
        "mint_address": row.mint_address,
        "pool_address": row.pool_address,
        "evidence_source": row.evidence_source,
        "stored_status": row.status,
        "reject_reason": row.reject_reason,
        "currently_fresh": currently_fresh,
        "executable": False,
        "price_source": row.price_source,
        "price_usd": row.price_usd,
        "price_observed_at": price_observed.isoformat() if price_observed else None,
        "price_freshness_basis": row.price_freshness_basis,
        "price_age_seconds": price_age,
        "price_current_status": price_status,
        "tx_signature": row.tx_signature,
        "trade_block_number": row.trade_block_number,
        "reserve_source": row.reserve_source,
        "reserve_snapshot_slot": row.reserve_snapshot_slot,
        "reserve_block_time": row.reserve_block_time,
        "reserve_observed_at": reserve_observed.isoformat() if reserve_observed else None,
        "liquidity_freshness_basis": row.liquidity_freshness_basis,
        "reserve_age_seconds": reserve_age,
        "reserve_current_status": reserve_status,
        "base_mint": row.base_mint,
        "quote_mint": row.quote_mint,
        "base_amount_raw": row.base_amount_raw,
        "quote_amount_raw": row.quote_amount_raw,
        "base_ui_amount": row.base_ui_amount,
        "quote_ui_amount": row.quote_ui_amount,
        "base_decimals": row.base_decimals,
        "quote_decimals": row.quote_decimals,
        "liquidity_usd": None,
        "ingested_at": ingested.isoformat() if ingested else None,
        "ingestion_age_seconds": (now - ingested).total_seconds() if ingested else None,
        "previous_evidence_id": row.previous_evidence_id,
        "missing_for_fill_model": _load_json_list(row.missing_for_fill_model_json),
        "notes": row.notes,
        "details": _load_json_obj(row.details_json),
    }


def _component_status(
    observed_at: datetime | None,
    now: datetime,
    window: float,
    *,
    basis: str | None,
    future_skew_seconds: float,
) -> tuple[float | None, str]:
    if observed_at is None:
        return None, COMPONENT_MISSING
    if basis and basis != FRESHNESS_PROVIDER:
        age = (now - observed_at).total_seconds()
        return age, COMPONENT_UNPROVEN
    age = (now - observed_at).total_seconds()
    if age < -float(future_skew_seconds):
        return age, COMPONENT_FUTURE
    if age > window:
        return age, COMPONENT_STALE
    return age, COMPONENT_FRESH


def _dec_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def _load_json_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _load_json_obj(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
