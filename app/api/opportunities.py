"""Opportunity ranking API. Paper intelligence only. No live trading."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import IntelligenceScan, OpportunityAssessment, Token, TokenRiskAssessment
from app.schemas import (
    OpportunityAssessmentOut,
    OpportunityComponentOut,
    OpportunityFreshnessOut,
    OpportunityHistoryResponse,
    OpportunityListResponse,
    OpportunityScanRequest,
    OpportunityScanResponse,
    OpportunityStatusResponse,
    TokenOpportunityOut,
)
from app.services.opportunity_scan import (
    describe_staleness,
    latest_opportunity,
    scan_opportunities,
    usable_snapshot_windows,
)
from app.services.opportunity_scoring import UNSCORED, classify_opportunity
from app.services.security_freshness import evaluate_security_freshness
from app.services.token_intelligence import _latest_rows
from app.timeutil import utc_now

router = APIRouter(prefix="/api/v1/opportunities", tags=["opportunities"])


@router.post("/scan", response_model=OpportunityScanResponse)
def scan_opportunities_endpoint(
    payload: OpportunityScanRequest = Body(default_factory=OpportunityScanRequest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OpportunityScanResponse:
    result = scan_opportunities(
        db,
        settings,
        limit=payload.limit,
        force=payload.force,
    )
    return OpportunityScanResponse(
        status=result.status,
        tokens_considered=result.tokens_considered,
        tokens_scanned=result.tokens_scanned,
        skipped=result.skipped,
        scored=result.scored,
        low_confidence=result.low_confidence,
        insufficient_data=result.insufficient_data,
        high_opportunity=result.high_opportunity,
        watchlist=result.watchlist,
        low_opportunity=result.low_opportunity,
        reliable_classifications=result.reliable_classifications,
        tokens_with_narrative_matches=result.tokens_with_narrative_matches,
        tokens_with_confirmed_security=result.tokens_with_confirmed_security,
        tokens_with_single_snapshot=result.tokens_with_single_snapshot,
        errors=result.errors,
        started_at=result.started_at,
        finished_at=result.finished_at,
    )


@router.get("/status", response_model=OpportunityStatusResponse)
def opportunity_status(db: Session = Depends(get_db)) -> OpportunityStatusResponse:
    row = db.scalar(
        select(IntelligenceScan)
        .where(IntelligenceScan.scan_type == "opportunity")
        .order_by(IntelligenceScan.started_at.desc())
        .limit(1)
    )
    stamp = None
    if row and (row.finished_at or row.started_at):
        stamp = (row.finished_at or row.started_at).isoformat()
    return OpportunityStatusResponse(
        last_scan_status=row.status if row else "never",
        last_scan_at=stamp,
        tokens_scanned=row.items_saved if row else None,
        note=(
            "GET returns stored opportunity assessments only. It does not scan, evaluate, "
            "or persist scores. POST /scan writes new historical assessments."
        ),
    )


@router.get("", response_model=OpportunityListResponse)
def list_opportunities(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    assessment_status: str | None = Query(default=None),
    ranking_label: str | None = Query(default=None),
    min_confidence: float | None = Query(default=None, ge=0, le=1),
    min_liquidity_usd: float | None = Query(default=None, ge=0),
    exclude_insufficient: bool = Query(default=False),
    include_stale: bool = Query(
        default=False,
        description="Kept for compatibility. GET never recomputes; stale stored rows are always returned labeled stale.",
    ),
) -> OpportunityListResponse:
    _ = include_stale
    now = utc_now()
    tokens = list(db.scalars(select(Token)).all())
    token_ids = [token.id for token in tokens]
    windows = usable_snapshot_windows(db, token_ids, now)
    persisted_map = _latest_rows(
        db, OpportunityAssessment, token_ids, OpportunityAssessment.assessed_at, OpportunityAssessment.id
    )
    risk_map = _latest_rows(
        db, TokenRiskAssessment, token_ids, TokenRiskAssessment.scanned_at, TokenRiskAssessment.id
    )
    ranked: list[TokenOpportunityOut] = []
    for token in tokens:
        payload = _stored_token_out(
            token,
            settings,
            now=now,
            persisted=persisted_map.get(token.id),
            window=windows.get(token.id, (0, None, None)),
            risk=risk_map.get(token.id),
        )
        viewed = payload.assessment
        if viewed is None:
            continue
        if assessment_status and viewed.status != assessment_status:
            continue
        if ranking_label and viewed.ranking_label != ranking_label:
            continue
        if exclude_insufficient and viewed.status in {"INSUFFICIENT_DATA", UNSCORED}:
            continue
        if min_confidence is not None and viewed.confidence < min_confidence:
            continue
        if min_liquidity_usd is not None and (payload.liquidity_usd is None or payload.liquidity_usd < min_liquidity_usd):
            continue
        ranked.append(payload)
    ranked.sort(
        key=lambda item: (
            not (item.freshness.is_stale if item.freshness else False),
            item.assessment.opportunity_score is not None,
            item.assessment.opportunity_score if item.assessment and item.assessment.opportunity_score is not None else -1,
        ),
        reverse=True,
    )
    return OpportunityListResponse(
        items=ranked[offset : offset + limit],
        total=len(ranked),
        limit=limit,
        offset=offset,
    )


@router.get("/{token_address}", response_model=TokenOpportunityOut)
def get_opportunity(
    token_address: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenOpportunityOut:
    token = db.scalar(select(Token).where(Token.token_address == token_address))
    if token is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")
    return _stored_token_out(
        token,
        settings,
        now=utc_now(),
        persisted=latest_opportunity(db, token.id),
        window=usable_snapshot_windows(db, [token.id]).get(token.id, (0, None, None)),
        risk=db.scalar(
            select(TokenRiskAssessment)
            .where(TokenRiskAssessment.token_id == token.id)
            .order_by(TokenRiskAssessment.scanned_at.desc(), TokenRiskAssessment.id.desc())
            .limit(1)
        ),
    )


@router.get("/{token_address}/history", response_model=OpportunityHistoryResponse)
def get_opportunity_history(
    token_address: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OpportunityHistoryResponse:
    token = db.scalar(select(Token).where(Token.token_address == token_address))
    if token is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")
    rows = list(
        db.scalars(
            select(OpportunityAssessment)
            .where(OpportunityAssessment.token_id == token.id)
            .order_by(OpportunityAssessment.assessed_at.asc())
        ).all()
    )
    return OpportunityHistoryResponse(
        token_address=token.token_address,
        items=[_assessment_out(row, settings) for row in rows],
    )


def _stored_token_out(
    token: Token,
    settings: Settings,
    *,
    now: datetime,
    persisted: OpportunityAssessment | None,
    window: tuple[int, datetime | None, float | None],
    risk: TokenRiskAssessment | None,
) -> TokenOpportunityOut:
    current_count, last_snap, liquidity = window
    if persisted is None:
        stale, reason = True, "No persisted opportunity assessment."
        viewed = _unscored_out(now, current_count, last_snap)
        source = "missing_stored_assessment"
        assessed_at = None
        assessment_count = None
    else:
        stale, reason = describe_staleness(persisted, current_count, last_snap, now)
        viewed = _assessment_out(persisted, settings)
        source = "persisted"
        assessed_at = persisted.assessed_at
        assessment_count = viewed.snapshot_count

    security_freshness = evaluate_security_freshness(risk, settings, now)
    security_stale = bool(security_freshness.stale)
    age = None
    if assessed_at is not None:
        stamp = assessed_at if assessed_at.tzinfo else assessed_at.replace(tzinfo=timezone.utc)
        age = max((now - stamp).total_seconds(), 0)
    return TokenOpportunityOut(
        token_address=token.token_address,
        symbol=token.symbol,
        name=token.name,
        liquidity_usd=liquidity,
        snapshot_count=current_count,
        last_snapshot_at=last_snap,
        assessment=viewed,
        freshness=OpportunityFreshnessOut(
            assessed_at=assessed_at,
            persisted_assessed_at=persisted.assessed_at if persisted else None,
            assessment_snapshot_count=assessment_count,
            current_snapshot_count=current_count,
            assessment_age_seconds=age,
            is_stale=stale,
            stale_reason=reason,
            source=source,
            security_is_stale=security_stale,
            security_stale_reason=security_freshness.reason if security_stale else None,
            stored_status=persisted.status if persisted is not None else None,
            stored_ranking_label=persisted.ranking_label if persisted is not None else None,
        ),
    )


def _unscored_out(
    now: datetime,
    snapshot_count: int,
    last_snapshot_at: datetime | None,
) -> OpportunityAssessmentOut:
    return OpportunityAssessmentOut(
        status=UNSCORED,
        ranking_label=UNSCORED,
        opportunity_score=None,
        positive_opportunity_score=None,
        security_adjustment=0.0,
        confidence=0.0,
        data_completeness=0.0,
        available_components=[],
        missing_components=[],
        positive_signals=[],
        negative_signals=[],
        warnings=["No stored opportunity assessment."],
        components=[],
        explanation="No stored opportunity assessment. GET does not evaluate or persist scores.",
        assessed_at=now,
        snapshot_count=snapshot_count or None,
        last_snapshot_at=last_snapshot_at,
        snapshot_age_hours=None,
        narrative_match_count=None,
        security_coverage=None,
    )


def _assessment_out(row: OpportunityAssessment, settings: Settings) -> OpportunityAssessmentOut:
    status, label = classify_opportunity(
        settings,
        positive_opportunity_score=row.positive_opportunity_score,
        opportunity_score=row.opportunity_score,
        data_completeness=row.data_completeness or 0.0,
        confidence=row.confidence or 0.0,
    )
    explanation = row.explanation or ""
    if status != row.status or label != row.ranking_label:
        explanation = (
            f"{status}/{label}: re-evaluated against completeness "
            f">= {settings.opportunity_min_completeness:.2f} and confidence "
            f">= {settings.opportunity_min_confidence:.2f}. "
            f"Stored completeness={row.data_completeness:.2f}, confidence={row.confidence:.2f}. "
            f"Observed scores are retained. Original stored note: {explanation}"
        )
    return OpportunityAssessmentOut(
        status=status,
        ranking_label=label,
        opportunity_score=row.opportunity_score,
        positive_opportunity_score=row.positive_opportunity_score,
        security_adjustment=row.security_adjustment,
        confidence=row.confidence,
        data_completeness=row.data_completeness,
        available_components=_json_list(row.available_components_json),
        missing_components=_json_list(row.missing_components_json),
        positive_signals=_json_list(row.positive_signals_json),
        negative_signals=_json_list(row.negative_signals_json),
        warnings=_json_list(row.warnings_json),
        components=_component_models(row.component_scores_json),
        explanation=explanation,
        assessed_at=row.assessed_at,
        snapshot_count=row.snapshot_count,
        last_snapshot_at=row.last_snapshot_at,
        snapshot_age_hours=row.snapshot_age_hours,
        narrative_match_count=row.narrative_match_count,
        security_coverage=row.security_coverage,
    )


def _json_list(raw: str | None) -> list[str]:
    try:
        payload = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    return [str(item) for item in payload]


def _component_models(raw: str | None) -> list[OpportunityComponentOut]:
    try:
        payload = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    items: list[OpportunityComponentOut] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        items.append(
            OpportunityComponentOut(
                name=str(item.get("name") or ""),
                weight=float(item.get("weight") or 0),
                score=item.get("score"),
                confidence=float(item.get("confidence") or 0),
                status=str(item.get("status") or "UNAVAILABLE"),
                explanation=str(item.get("explanation") or ""),
                metrics=item.get("metrics") if isinstance(item.get("metrics"), dict) else {},
            )
        )
    return items
