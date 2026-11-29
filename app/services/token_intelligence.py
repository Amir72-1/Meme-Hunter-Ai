"""Read-only unified token intelligence. Stored rows only. No HTTP, RPC, or writes."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, load_only

from app.config import Settings
from app.models import (
    MarketSnapshot,
    OpportunityAssessment,
    PaperPairIdentityEvidence,
    Token,
    TokenRiskAssessment,
)
from app.services.opportunity_scan import describe_staleness
from app.services.opportunity_scoring import classify_opportunity
from app.services.pumpswap_pair_identity import IDENTITY_NOT_CONFIGURED, identity_table_exists
from app.services.risk_scoring import classify_measurements
from app.services.security_freshness import evaluate_security_freshness
from app.timeutil import as_utc

SNAPSHOT_STALE_SECONDS = 3600.0
ALLOWED_SORTS = {
    "last_discovered_at",
    "symbol",
    "price_usd",
    "liquidity_usd",
    "security_score",
    "opportunity_score",
    "snapshot_at",
    "snapshot_age_seconds",
}


def _json_unknown_categories(raw: str | None) -> list[str]:
    try:
        payload = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    names: list[str] = []
    for item in payload:
        if isinstance(item, dict) and str(item.get("status") or "").upper() == "UNKNOWN":
            name = str(item.get("name") or "").strip()
            if name:
                names.append(name)
    return names


def _latest_rows(session: Session, model, token_ids: list[int], time_col, id_col) -> dict[int, Any]:
    if not token_ids:
        return {}
    ranked = (
        select(
            model.token_id.label("token_id"),
            id_col.label("row_id"),
            func.row_number()
            .over(partition_by=model.token_id, order_by=(time_col.desc(), id_col.desc()))
            .label("rn"),
        )
        .where(model.token_id.in_(token_ids))
        .subquery()
    )
    id_stmt = select(ranked.c.row_id).where(ranked.c.rn == 1)
    rows = session.scalars(select(model).where(id_col.in_(id_stmt))).all()
    return {row.token_id: row for row in rows}


def _snapshot_stats(session: Session, token_ids: list[int]) -> dict[int, tuple[int, datetime | None]]:
    if not token_ids:
        return {}
    stmt = (
        select(
            MarketSnapshot.token_id,
            func.count(MarketSnapshot.id),
            func.max(MarketSnapshot.recorded_at),
        )
        .where(MarketSnapshot.token_id.in_(token_ids))
        .group_by(MarketSnapshot.token_id)
    )
    return {token_id: (int(count), last_at) for token_id, count, last_at in session.execute(stmt)}


def _latest_snapshots_with_stats(
    session: Session, token_ids: list[int]
) -> tuple[dict[int, Any], dict[int, tuple[int, datetime | None]]]:
    if not token_ids:
        return {}, {}
    ranked = (
        select(
            MarketSnapshot.token_id.label("token_id"),
            MarketSnapshot.recorded_at.label("recorded_at"),
            MarketSnapshot.price_usd.label("price_usd"),
            MarketSnapshot.liquidity_usd.label("liquidity_usd"),
            MarketSnapshot.market_cap.label("market_cap"),
            func.count(MarketSnapshot.id).over(partition_by=MarketSnapshot.token_id).label("snap_count"),
            func.row_number()
            .over(
                partition_by=MarketSnapshot.token_id,
                order_by=(MarketSnapshot.recorded_at.desc(), MarketSnapshot.id.desc()),
            )
            .label("rn"),
        )
        .where(MarketSnapshot.token_id.in_(token_ids))
        .subquery()
    )
    rows = session.execute(select(ranked).where(ranked.c.rn == 1)).all()
    snapshots: dict[int, Any] = {}
    stats: dict[int, tuple[int, datetime | None]] = {}
    for row in rows:
        snapshots[row.token_id] = SimpleNamespace(
            recorded_at=row.recorded_at,
            price_usd=row.price_usd,
            liquidity_usd=row.liquidity_usd,
            market_cap=row.market_cap,
        )
        stats[row.token_id] = (int(row.snap_count), row.recorded_at)
    return snapshots, stats


def _latest_identity(session: Session, mints: list[str]) -> tuple[bool, dict[str, Any]]:
    if not identity_table_exists(session):
        return False, {}
    if not mints:
        return True, {}
    ranked = (
        select(
            PaperPairIdentityEvidence.mint_address.label("mint_address"),
            PaperPairIdentityEvidence.id.label("row_id"),
            func.row_number()
            .over(
                partition_by=PaperPairIdentityEvidence.mint_address,
                order_by=(
                    PaperPairIdentityEvidence.ingested_at.desc(),
                    PaperPairIdentityEvidence.id.desc(),
                ),
            )
            .label("rn"),
        )
        .where(PaperPairIdentityEvidence.mint_address.in_(mints))
        .subquery()
    )
    id_stmt = select(ranked.c.row_id).where(ranked.c.rn == 1)
    rows = session.scalars(select(PaperPairIdentityEvidence).where(PaperPairIdentityEvidence.id.in_(id_stmt))).all()
    return True, {row.mint_address: row for row in rows}


def _age_seconds(stamp: datetime | None, now: datetime) -> float | None:
    aware = as_utc(stamp)
    if aware is None:
        return None
    return max((now - aware).total_seconds(), 0.0)


def _sort_key(item: dict[str, Any], sort: str) -> tuple:
    mapping = {
        "last_discovered_at": item.get("last_discovered_at"),
        "symbol": (item.get("symbol") or item.get("name") or "").lower(),
        "price_usd": item.get("price_usd"),
        "liquidity_usd": item.get("liquidity_usd"),
        "security_score": item.get("security_score"),
        "opportunity_score": item.get("opportunity_score"),
        "snapshot_at": item.get("latest_snapshot_at"),
        "snapshot_age_seconds": item.get("snapshot_age_seconds"),
    }
    value = mapping.get(sort)
    missing = value is None
    return (missing, value)


def list_token_intelligence(
    session: Session,
    settings: Settings,
    *,
    limit: int = 20,
    offset: int = 0,
    q: str | None = None,
    min_liquidity: float | None = None,
    sort: str = "last_discovered_at",
    order: str = "desc",
    opportunity_status: str | None = None,
    ranking_label: str | None = None,
    security_status: str | None = None,
    identity_status: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = as_utc(now) or datetime.now(timezone.utc)
    sort = sort if sort in ALLOWED_SORTS else "last_discovered_at"
    descending = (order or "desc").lower() != "asc"

    stmt = select(Token).options(
        load_only(
            Token.id,
            Token.token_address,
            Token.name,
            Token.symbol,
            Token.pair_address,
            Token.dex_name,
            Token.last_discovered_at,
        )
    )
    if q:
        pattern = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Token.name).like(pattern),
                func.lower(Token.symbol).like(pattern),
                func.lower(Token.token_address).like(pattern),
            )
        )
    page_sorts = {"last_discovered_at", "symbol"}
    needs_full = bool(
        min_liquidity is not None
        or opportunity_status
        or ranking_label
        or security_status
        or identity_status
        or sort not in page_sorts
    )
    if sort == "symbol":
        symbol_key = func.lower(func.coalesce(Token.symbol, Token.name, ""))
        order_cols = (
            (symbol_key.desc(), Token.id.desc()) if descending else (symbol_key.asc(), Token.id.asc())
        )
    else:
        nulls_first = (Token.last_discovered_at.is_(None))
        if descending:
            order_cols = (nulls_first.desc(), Token.last_discovered_at.desc(), Token.id.desc())
        else:
            order_cols = (nulls_first.asc(), Token.last_discovered_at.asc(), Token.id.asc())

    if not needs_full:
        count_stmt = select(func.count(Token.id))
        if q:
            count_stmt = count_stmt.where(stmt.whereclause)
        total = int(session.scalar(count_stmt) or 0)
        tokens = list(session.scalars(stmt.order_by(*order_cols).offset(offset).limit(limit)).all())
        rows = _hydrate_intelligence_rows(session, settings, tokens, now)
        page = rows
    else:
        tokens = list(session.scalars(stmt.order_by(*order_cols)).all())
        rows = _hydrate_intelligence_rows(session, settings, tokens, now)
        if min_liquidity is not None:
            rows = [
                row
                for row in rows
                if row.get("liquidity_usd") is not None and row["liquidity_usd"] >= min_liquidity
            ]
        if opportunity_status:
            rows = [row for row in rows if row["opportunity_status"] == opportunity_status]
        if ranking_label:
            rows = [row for row in rows if row["opportunity_classification"] == ranking_label]
        if security_status:
            rows = [row for row in rows if row["security_status"] == security_status]
        if identity_status:
            rows = [row for row in rows if row["identity_status"] == identity_status]
        rows.sort(key=lambda item: _sort_key(item, sort), reverse=descending)
        total = len(rows)
        page = rows[offset : offset + limit]
    return {
        "items": page,
        "total": total,
        "limit": limit,
        "offset": offset,
        "sort": sort,
        "order": "desc" if descending else "asc",
    }


def _hydrate_intelligence_rows(
    session: Session,
    settings: Settings,
    tokens: list[Token],
    now: datetime,
) -> list[dict[str, Any]]:
    token_ids = [token.id for token in tokens]
    snapshots, stats = _latest_snapshots_with_stats(session, token_ids)
    risks = _latest_rows(
        session, TokenRiskAssessment, token_ids, TokenRiskAssessment.scanned_at, TokenRiskAssessment.id
    )
    opportunities = _latest_rows(
        session, OpportunityAssessment, token_ids, OpportunityAssessment.assessed_at, OpportunityAssessment.id
    )
    identity_ok, identities = _latest_identity(session, [token.token_address for token in tokens])
    return [
        _row(
            token=token,
            snapshot=snapshots.get(token.id),
            stats=stats.get(token.id, (0, None)),
            risk=risks.get(token.id),
            opportunity=opportunities.get(token.id),
            identity_configured=identity_ok,
            identity=identities.get(token.token_address),
            settings=settings,
            now=now,
        )
        for token in tokens
    ]


def _row(
    *,
    token: Token,
    snapshot: MarketSnapshot | None,
    stats: tuple[int, datetime | None],
    risk: TokenRiskAssessment | None,
    opportunity: OpportunityAssessment | None,
    identity_configured: bool,
    identity: PaperPairIdentityEvidence | None,
    settings: Settings,
    now: datetime,
) -> dict[str, Any]:
    missing: list[str] = []
    snap_at = snapshot.recorded_at if snapshot is not None else None
    age = _age_seconds(snap_at, now)
    if snapshot is None:
        missing.append("snapshot")
        freshness = "MISSING"
    elif age is not None and age > SNAPSHOT_STALE_SECONDS:
        freshness = "STALE"
    else:
        freshness = "FRESH"
    if snapshot is not None and snapshot.liquidity_usd is None:
        missing.append("liquidity")
    if snapshot is not None and snapshot.price_usd is None:
        missing.append("price")

    security_status = None
    security_score = None
    security_band = None
    security_confidence = None
    security_completeness = None
    security_scanned_at = None
    security_stale = False
    unknown: list[str] = []
    if risk is None:
        missing.append("security")
    else:
        classified = classify_measurements(
            settings,
            completeness=risk.completeness or 0.0,
            confidence=risk.confidence or 0.0,
            observed_risk=risk.observed_risk,
            observed_risk_band=risk.observed_risk_band,
            stored_risk_score=risk.risk_score,
            stored_risk_band=risk.risk_band,
        )
        security_status = classified.status
        security_score = classified.risk_score
        security_band = classified.risk_band
        security_confidence = risk.confidence
        security_completeness = risk.completeness
        security_scanned_at = risk.scanned_at
        security_stale = evaluate_security_freshness(risk, settings, now).stale
        unknown = _json_unknown_categories(risk.category_scores_json)
        if classified.status in {"INSUFFICIENT_DATA", "LOW_CONFIDENCE"}:
            missing.append("security_reliable_classification")

    opp_status = None
    opp_score = None
    opp_label = None
    opp_conf = None
    opp_complete = None
    opp_at = None
    opp_stale = False
    opp_reason = None
    snap_count, last_snap = stats
    if opportunity is None:
        missing.append("opportunity")
        opp_stale = True
        opp_reason = "No persisted opportunity assessment."
    else:
        opp_status, opp_label = classify_opportunity(
            settings,
            positive_opportunity_score=opportunity.positive_opportunity_score,
            opportunity_score=opportunity.opportunity_score,
            data_completeness=opportunity.data_completeness or 0.0,
            confidence=opportunity.confidence or 0.0,
        )
        if opp_status != "SCORED":
            opp_score = None
        else:
            opp_score = opportunity.opportunity_score
        opp_conf = opportunity.confidence
        opp_complete = opportunity.data_completeness
        opp_at = opportunity.assessed_at
        opp_stale, opp_reason = describe_staleness(opportunity, snap_count, last_snap, now)

    if not identity_configured:
        ident_status = IDENTITY_NOT_CONFIGURED
        matches = None
    elif identity is None:
        ident_status = "MISSING"
        matches = None
        missing.append("identity")
    else:
        ident_status = identity.status
        tracked = (token.pair_address or "").strip()
        matches = bool(tracked) and identity.pool_address == tracked
        if ident_status != "VERIFIED":
            missing.append("identity_verified")

    return {
        "token_address": token.token_address,
        "name": token.name,
        "symbol": token.symbol,
        "tracked_pool": token.pair_address,
        "dex_name": token.dex_name,
        "last_discovered_at": token.last_discovered_at,
        "latest_snapshot_at": snap_at,
        "price_usd": snapshot.price_usd if snapshot is not None else None,
        "liquidity_usd": snapshot.liquidity_usd if snapshot is not None else None,
        "market_cap": snapshot.market_cap if snapshot is not None else None,
        "snapshot_freshness": freshness,
        "snapshot_age_seconds": age,
        "security_status": security_status,
        "security_score": security_score,
        "security_band": security_band,
        "security_confidence": security_confidence,
        "security_completeness": security_completeness,
        "security_scanned_at": security_scanned_at,
        "security_stale": security_stale,
        "security_unknown_categories": unknown,
        "opportunity_status": opp_status,
        "opportunity_score": opp_score,
        "opportunity_classification": opp_label,
        "opportunity_confidence": opp_conf,
        "opportunity_completeness": opp_complete,
        "opportunity_assessed_at": opp_at,
        "opportunity_stale": opp_stale,
        "opportunity_stale_reason": opp_reason,
        "identity_configured": identity_configured,
        "identity_status": ident_status,
        "identity_matches_tracked_pool": matches,
        "identity_live_guarantee": False,
        "missing": missing,
    }
