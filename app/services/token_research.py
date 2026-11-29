"""Read-only consolidated token research. Stored rows only. No HTTP, RPC, scans, or writes."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    MarketSnapshot,
    OpportunityAssessment,
    PaperMarketQuote,
    PaperOrder,
    PaperPairIdentityEvidence,
    Token,
    TokenRiskAssessment,
)
from app.schemas import MarketSnapshotOut, TokenIntelligenceOut
from app.services.combined_evidence_store import CombinedEvidenceStoreError, inspect_combined_evidence
from app.services.opportunity_scoring import classify_opportunity
from app.services.paper_quote_service import FRESHNESS_PROVIDER
from app.services.paper_trading import ENTRY_PAIR_WARNING
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.pumpswap_pair_identity import identity_table_exists
from app.services.risk_scoring import classify_measurements
from app.services.token_intelligence import _row, _snapshot_stats
from app.timeutil import as_utc

DEFAULT_HISTORY_LIMIT = 50
MAX_HISTORY_LIMIT = 100
ASSESSMENT_LIMIT = 20
ORDER_LIMIT = 20

RESEARCH_NOTE = (
    "GET /api/v1/tokens/{mint}/research is stored data only. "
    "Missing observations stay missing. Stale assessments are not current signals. "
    "Historical VERIFIED identity is not a live guarantee. "
    "executable is always false. No HTTP, RPC, scans, or database writes."
)


def _has_table(session: Session, name: str) -> bool:
    bind = session.get_bind()
    return bind is not None and sa_inspect(bind).has_table(name)


def _json_list(raw: str | None) -> list:
    try:
        payload = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return payload if isinstance(payload, list) else []


def _json_obj(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _security_item(row: TokenRiskAssessment, settings: Settings) -> dict[str, Any]:
    classified = classify_measurements(
        settings,
        completeness=row.completeness or 0.0,
        confidence=row.confidence or 0.0,
        observed_risk=row.observed_risk,
        observed_risk_band=row.observed_risk_band,
        stored_risk_score=row.risk_score,
        stored_risk_band=row.risk_band,
    )
    return {
        "id": row.id,
        "scanned_at": row.scanned_at,
        "source": row.source,
        "stored_status": row.status,
        "status": classified.status,
        "observed_risk": row.observed_risk,
        "risk_score": classified.risk_score,
        "risk_band": classified.risk_band,
        "confidence": row.confidence,
        "completeness": row.completeness,
        "unknown_categories": [
            str(item.get("name") or "").strip()
            for item in _json_list(row.category_scores_json)
            if isinstance(item, dict) and str(item.get("status") or "").upper() == "UNKNOWN" and str(item.get("name") or "").strip()
        ],
        "warnings": [str(item) for item in _json_list(row.warnings_json)],
        "explanation": row.explanation,
    }


def _opportunity_item(row: OpportunityAssessment, settings: Settings) -> dict[str, Any]:
    status, label = classify_opportunity(
        settings,
        positive_opportunity_score=row.positive_opportunity_score,
        opportunity_score=row.opportunity_score,
        data_completeness=row.data_completeness or 0.0,
        confidence=row.confidence or 0.0,
    )
    return {
        "id": row.id,
        "assessed_at": row.assessed_at,
        "stored_status": row.status,
        "stored_ranking_label": row.ranking_label,
        "status": status,
        "ranking_label": label,
        "opportunity_score": row.opportunity_score if status == "SCORED" else None,
        "confidence": row.confidence,
        "data_completeness": row.data_completeness,
        "explanation": row.explanation,
    }


def _identity_item(row: PaperPairIdentityEvidence, tracked: str | None, *, superseded: bool) -> dict[str, Any]:
    pool = (row.pool_address or "").strip()
    tracked_s = (tracked or "").strip()
    return {
        "id": row.id,
        "pool_address": row.pool_address,
        "program_id": row.program_id,
        "verified_base_mint": row.verified_base_mint,
        "verified_quote_mint": row.verified_quote_mint,
        "stored_status": row.status,
        "reject_reason": row.reject_reason,
        "matches_tracked_pool": bool(tracked_s) and pool == tracked_s,
        "superseded": superseded,
        "context_slot": row.context_slot,
        "verified_at": row.verified_at,
        "ingested_at": row.ingested_at,
        "live_guarantee": False,
        "evidence_source": row.evidence_source,
        "identity_freshness_policy": row.identity_freshness_policy,
    }


def _quote_research(row: PaperMarketQuote | None, now: datetime) -> dict[str, Any] | None:
    if row is None:
        return None
    retrieved = as_utc(row.retrieved_at)
    observed = as_utc(row.market_observed_at) if row.market_observed_at else None
    retrieval_age = max(0.0, (now - retrieved).total_seconds()) if retrieved else None
    quote_age = max(0.0, (now - observed).total_seconds()) if observed else None
    unsupported = (
        row.status != "ACCEPTED"
        or (row.freshness_basis or "") != FRESHNESS_PROVIDER
        or observed is None
        or not (row.pair_address or "").strip()
    )
    return {
        "id": row.id,
        "token_id": row.token_id,
        "mint_address": row.mint_address,
        "pair_address": row.pair_address,
        "dex_name": row.dex_name,
        "price_usd": row.price_usd,
        "liquidity_usd": row.liquidity_usd,
        "market_cap": row.market_cap,
        "source": row.source,
        "retrieved_at": retrieved,
        "market_observed_at": observed,
        "provider_timestamp_raw": row.provider_timestamp_raw,
        "freshness_basis": row.freshness_basis,
        "status": row.status,
        "reject_reason": row.reject_reason,
        "pair_match_status": row.pair_match_status,
        "retrieval_age_seconds": retrieval_age,
        "quote_age_seconds": quote_age,
        "unsupported_provenance": unsupported,
        "executable": False,
        "external_request": False,
        "note": "Stored paper_market_quotes row. Research never promotes executable quotes.",
    }


def _order_inspect(order: PaperOrder, tracked: str | None, mint: str) -> dict[str, Any]:
    assumptions = _json_obj(order.assumptions_json)
    quote_pair = None
    if assumptions:
        raw = assumptions.get("quote_pair_address") or assumptions.get("pair_address") or assumptions.get("pool_address")
        quote_pair = str(raw).strip() if raw else None
    tracked_s = (tracked or "").strip() or None
    warning = None
    notes: list[str] = []
    if quote_pair and tracked_s and quote_pair != tracked_s:
        warning = ENTRY_PAIR_WARNING
        notes.append("Recorded entry quote pair differs from the currently tracked pool.")
        if mint == GATO_MINT:
            notes.append(
                "GATO historical entry quote came from a different pool than the verified tracked PumpSwap pool. "
                "This is a recorded provenance warning, not a rewritten fill."
            )
    elif mint == GATO_MINT and quote_pair and tracked_s and quote_pair == tracked_s:
        notes.append("GATO order recorded against the tracked pool. Fill is still historical paper simulation.")
    elif mint == GATO_MINT:
        warning = ENTRY_PAIR_WARNING
        notes.append(
            "GATO paper order: inspect recorded quote_pair_address against the tracked PumpSwap pool. "
            "Historical entry quotes from a different pool are unsupported provenance."
        )
    notes.append("Historical paper order as recorded. Not recalculated. Not verified strategy performance.")
    return {
        "id": order.id,
        "client_order_id": order.client_order_id,
        "mint_address": order.mint_address,
        "side": order.side,
        "status": order.status,
        "recorded_entry_price": order.observed_price_usd,
        "simulated_price_usd": order.simulated_price_usd,
        "source_quote": assumptions.get("observed_price_field") if assumptions else None,
        "pool_address": quote_pair,
        "tracked_pool": tracked_s,
        "slippage_bps": order.slippage_bps,
        "fee_bps": order.fee_bps,
        "fee_usd": order.fee_usd,
        "slippage_usd": order.slippage_usd,
        "quantity": order.fill_quantity,
        "cost_basis": order.fill_notional_usd,
        "paper_quote_id": order.paper_quote_id,
        "entry_pair_warning": warning,
        "assumptions": assumptions or None,
        "notes": notes,
        "created_at": order.created_at,
        "filled_at": order.filled_at,
        "rewritten": False,
    }


def _warnings(
    *,
    summary: dict[str, Any],
    quote: dict[str, Any] | None,
    identity_status: str,
    orders: list[dict[str, Any]],
) -> list[str]:
    warnings: list[str] = []
    freshness = summary.get("snapshot_freshness")
    if freshness == "MISSING":
        warnings.append("MISSING_MARKET_OBSERVATIONS")
    elif freshness == "STALE":
        warnings.append("STALE_DATA")
    if summary.get("security_stale"):
        warnings.append("STALE_DATA")
    if summary.get("opportunity_stale"):
        warnings.append("STALE_DATA")
    status = summary.get("security_status")
    confidence = summary.get("security_confidence")
    if status in {"INSUFFICIENT_DATA", "LOW_CONFIDENCE"} or status is None:
        warnings.append("INSUFFICIENT_SECURITY_CONFIDENCE")
    elif confidence is not None and float(confidence) < 0.50:
        warnings.append("INSUFFICIENT_SECURITY_CONFIDENCE")
    if quote is None or quote.get("unsupported_provenance"):
        warnings.append("UNSUPPORTED_QUOTE_PROVENANCE")
    if identity_status != "VERIFIED":
        warnings.append("UNVERIFIED_POOL_IDENTITY")
    if any(order.get("entry_pair_warning") for order in orders):
        warnings.append("UNSUPPORTED_ENTRY_PAIR_PROVENANCE")
    # preserve order, unique
    seen: set[str] = set()
    unique: list[str] = []
    for item in warnings:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def get_token_research(
    session: Session,
    settings: Settings,
    token_address: str,
    *,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    now = as_utc(now) or datetime.now(timezone.utc)
    limit = min(max(int(history_limit), 1), MAX_HISTORY_LIMIT)
    assessment_limit = min(limit, ASSESSMENT_LIMIT)
    order_limit = min(limit, ORDER_LIMIT)

    token = session.scalar(select(Token).where(Token.token_address == token_address))
    if token is None:
        return None

    snapshots = list(
        session.scalars(
            select(MarketSnapshot)
            .where(MarketSnapshot.token_id == token.id)
            .order_by(MarketSnapshot.recorded_at.desc(), MarketSnapshot.id.desc())
            .limit(limit)
        ).all()
    )
    snapshot_truncated = len(snapshots) == limit
    snapshots_chrono = list(reversed(snapshots))

    risks = list(
        session.scalars(
            select(TokenRiskAssessment)
            .where(TokenRiskAssessment.token_id == token.id)
            .order_by(TokenRiskAssessment.scanned_at.desc(), TokenRiskAssessment.id.desc())
            .limit(assessment_limit)
        ).all()
    )
    opportunities = list(
        session.scalars(
            select(OpportunityAssessment)
            .where(OpportunityAssessment.token_id == token.id)
            .order_by(OpportunityAssessment.assessed_at.desc(), OpportunityAssessment.id.desc())
            .limit(assessment_limit)
        ).all()
    )

    configured = identity_table_exists(session)
    identity_rows: list[PaperPairIdentityEvidence] = []
    if configured:
        identity_rows = list(
            session.scalars(
                select(PaperPairIdentityEvidence)
                .where(PaperPairIdentityEvidence.mint_address == token.token_address)
                .order_by(PaperPairIdentityEvidence.ingested_at.desc(), PaperPairIdentityEvidence.id.desc())
                .limit(assessment_limit)
            ).all()
        )

    stats = _snapshot_stats(session, [token.id]).get(token.id, (0, None))
    latest_risk = risks[0] if risks else None
    latest_opp = opportunities[0] if opportunities else None
    latest_identity = identity_rows[0] if identity_rows else None
    summary = _row(
        token=token,
        snapshot=snapshots[0] if snapshots else None,
        stats=stats,
        risk=latest_risk,
        opportunity=latest_opp,
        identity_configured=configured,
        identity=latest_identity,
        settings=settings,
        now=now,
    )

    identity_history = [
        _identity_item(row, token.pair_address, superseded=index > 0) for index, row in enumerate(identity_rows)
    ]
    identity_payload = {
        "mint_address": token.token_address,
        "configured": configured,
        "status": summary["identity_status"],
        "tracked_pool_address": token.pair_address,
        "identity_gate_accepts": False,
        "identity_gate_reason": "Research reads stored identity rows only. The live identity gate is not executed.",
        "executable": False,
        "live_guarantee": False,
        "latest": identity_history[0] if identity_history else None,
        "history": identity_history,
        "count": len(identity_history),
        "truncated": configured and len(identity_rows) == assessment_limit,
        "note": "Historical VERIFIED is not a live guarantee. Missing identity is not verified.",
    }

    evidence_payload: dict[str, Any] = {
        "mint_address": token.token_address,
        "latest": None,
        "history": [],
        "count": 0,
        "executable": False,
        "quote_loader_source": False,
        "external_request": False,
        "wrote_database": False,
        "note": "Combined evidence table missing or mint has no stored rows.",
    }
    if _has_table(session, "paper_combined_evidence"):
        try:
            evidence_payload = inspect_combined_evidence(session, token.token_address, settings=settings, now=now, limit=limit)
        except CombinedEvidenceStoreError:
            evidence_payload = {
                **evidence_payload,
                "note": "Combined evidence was not inspected (invalid mint for evidence store or missing rows).",
            }
        evidence_payload["executable"] = False
        evidence_payload["external_request"] = False
        evidence_payload["wrote_database"] = False

    quote_row = session.scalar(
        select(PaperMarketQuote)
        .where(PaperMarketQuote.token_id == token.id)
        .order_by(PaperMarketQuote.retrieved_at.desc(), PaperMarketQuote.id.desc())
        .limit(1)
    )
    quote = _quote_research(quote_row, now)

    orders = list(
        session.scalars(
            select(PaperOrder)
            .where(PaperOrder.mint_address == token.token_address)
            .order_by(PaperOrder.id.desc())
            .limit(order_limit)
        ).all()
    )
    paper_orders = [_order_inspect(order, token.pair_address, token.token_address) for order in orders]

    security_history = [_security_item(row, settings) for row in risks]
    opportunity_history = [_opportunity_item(row, settings) for row in opportunities]
    warnings = _warnings(
        summary=summary,
        quote=quote,
        identity_status=str(summary.get("identity_status") or ""),
        orders=paper_orders,
    )

    return {
        "summary": TokenIntelligenceOut.model_validate(summary).model_dump(),
        "snapshots": [MarketSnapshotOut.model_validate(item).model_dump() for item in snapshots_chrono],
        "snapshot_limit": limit,
        "snapshot_truncated": snapshot_truncated and stats[0] > limit,
        "snapshot_count": stats[0],
        "security": {
            "latest": security_history[0] if security_history else None,
            "history": security_history,
            "limit": assessment_limit,
            "truncated": len(risks) == assessment_limit,
        },
        "opportunity": {
            "latest": opportunity_history[0] if opportunity_history else None,
            "history": opportunity_history,
            "limit": assessment_limit,
            "truncated": len(opportunities) == assessment_limit,
        },
        "identity": identity_payload,
        "evidence": evidence_payload,
        "quote": quote,
        "paper_orders": paper_orders,
        "warnings": warnings,
        "missing": summary.get("missing") or [],
        "executable": False,
        "wrote_database": False,
        "external_request": False,
        "scan": False,
        "note": RESEARCH_NOTE,
    }
