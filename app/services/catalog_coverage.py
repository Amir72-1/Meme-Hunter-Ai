"""Read-only catalog coverage. Stored rows only. No HTTP, RPC, scans, or writes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import MarketSnapshot, OpportunityAssessment, Token, TokenRiskAssessment
from app.services.offline_intelligence import historical_evidence_coverage
from app.services.opportunity_scoring import classify_opportunity
from app.services.risk_scoring import classify_measurements
from app.services.token_intelligence import SNAPSHOT_STALE_SECONDS, _age_seconds, _latest_rows
from app.timeutil import as_utc

COVERAGE_NOTE = (
    "Stored catalog coverage only. Unassessed is not low-risk. "
    "An observed lower-band score is not a safety certification. "
    "Missing liquidity is not treated as zero. Stale snapshots are not current prices. "
    "GET does not scan, write, or call RPC."
)


def get_catalog_coverage(
    session: Session,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = as_utc(now) or datetime.now(timezone.utc)
    token_ids = list(session.scalars(select(Token.id)))
    total = len(token_ids)
    snaps = _latest_rows(session, MarketSnapshot, token_ids, MarketSnapshot.recorded_at, MarketSnapshot.id)
    risks = _latest_rows(
        session, TokenRiskAssessment, token_ids, TokenRiskAssessment.scanned_at, TokenRiskAssessment.id
    )
    opps = _latest_rows(
        session, OpportunityAssessment, token_ids, OpportunityAssessment.assessed_at, OpportunityAssessment.id
    )

    snapshot_missing = 0
    snapshot_stale = 0
    snapshot_fresh = 0
    latest_missing_liquidity = 0
    latest_with_snapshot = 0
    for token_id in token_ids:
        snap = snaps.get(token_id)
        if snap is None:
            snapshot_missing += 1
            continue
        latest_with_snapshot += 1
        if snap.liquidity_usd is None:
            latest_missing_liquidity += 1
        age = _age_seconds(snap.recorded_at, now)
        if age is not None and age > SNAPSHOT_STALE_SECONDS:
            snapshot_stale += 1
        else:
            snapshot_fresh += 1

    unassessed_security = 0
    insufficient_security = 0
    observed_lower_risk = 0
    scored_other_security = 0
    for token_id in token_ids:
        risk = risks.get(token_id)
        if risk is None:
            unassessed_security += 1
            continue
        classified = classify_measurements(
            settings,
            completeness=risk.completeness or 0.0,
            confidence=risk.confidence or 0.0,
            observed_risk=risk.observed_risk,
            observed_risk_band=risk.observed_risk_band,
            stored_risk_score=risk.risk_score,
            stored_risk_band=risk.risk_band,
        )
        if classified.status in {"INSUFFICIENT_DATA", "LOW_CONFIDENCE"}:
            insufficient_security += 1
        elif classified.status == "scored" and classified.risk_band == "lower":
            observed_lower_risk += 1
        else:
            scored_other_security += 1

    unassessed_opportunity = 0
    insufficient_opportunity = 0
    scored_opportunity = 0
    high_opportunity = 0
    for token_id in token_ids:
        opp = opps.get(token_id)
        if opp is None:
            unassessed_opportunity += 1
            continue
        status, label = classify_opportunity(
            settings,
            positive_opportunity_score=opp.positive_opportunity_score,
            opportunity_score=opp.opportunity_score,
            data_completeness=opp.data_completeness or 0.0,
            confidence=opp.confidence or 0.0,
        )
        if status != "SCORED":
            insufficient_opportunity += 1
        else:
            scored_opportunity += 1
            if label == "HIGH_OPPORTUNITY":
                high_opportunity += 1

    missing_liq_pct = (
        round(latest_missing_liquidity / latest_with_snapshot, 6) if latest_with_snapshot else None
    )
    evidence = historical_evidence_coverage(session, settings, now=now)
    return {
        "tokens_total": total,
        "security": {
            "assessed": total - unassessed_security,
            "unassessed": unassessed_security,
            "insufficient_or_low_confidence": insufficient_security,
            "observed_lower_band": observed_lower_risk,
            "scored_other_bands": scored_other_security,
            "enough_stored_evidence_for_valid_assessment": evidence["security"][
                "enough_stored_evidence_for_valid_assessment"
            ],
            "missing_holder_concentration": evidence["security"]["missing_holder_concentration"],
            "missing_authority_information": evidence["security"]["missing_authority_information"],
            "missing_developer_activity": evidence["security"]["missing_developer_activity"],
            "missing_liquidity_information": evidence["security"]["missing_liquidity_information"],
            "failing_completeness_or_confidence_floor": evidence["security"][
                "failing_completeness_or_confidence_floor"
            ],
            "cannot_assess_reasons": evidence["security"]["cannot_assess_reasons"],
            "note": "Unassessed is not low-risk. Observed lower-band is not verified safe. Missing evidence is UNKNOWN.",
        },
        "opportunity": {
            "evaluated": total - unassessed_opportunity,
            "unassessed": unassessed_opportunity,
            "insufficient_or_unscored": insufficient_opportunity,
            "scored": scored_opportunity,
            "high_opportunity_scored": high_opportunity,
            "enough_historical_information_to_score": evidence["opportunity"][
                "enough_historical_information_to_score"
            ],
            "cannot_evaluate_reliably": evidence["opportunity"]["cannot_evaluate_reliably"],
            "cannot_assess_reasons": evidence["opportunity"]["cannot_assess_reasons"],
            "note": "Unscored and stale evaluations are not confirmed opportunities or live signals.",
        },
        "market": {
            "latest_snapshot_fresh": snapshot_fresh,
            "latest_snapshot_stale": snapshot_stale,
            "latest_snapshot_missing": snapshot_missing,
            "tokens_with_latest_snapshot": latest_with_snapshot,
            "latest_missing_liquidity": latest_missing_liquidity,
            "latest_missing_liquidity_pct": missing_liq_pct,
            "stale_after_seconds": SNAPSHOT_STALE_SECONDS,
            "note": "Freshness is vs the latest stored DexScreener snapshot only. Missing liquidity is not zero.",
        },
        "historical_evidence": {
            "security": evidence["security"],
            "opportunity": evidence["opportunity"],
            "note": "Stored-row availability only. Not current market proof.",
        },
        "signal_readiness": {
            "latest_snapshot_fresh": snapshot_fresh,
            "latest_snapshot_stale": snapshot_stale,
            "live_security_signal_ready": False,
            "live_opportunity_signal_ready": False,
            "note": (
                "Historical assessments are not current trading signals. "
                "Stale snapshots cannot be promoted to live scores. "
                "live_*_signal_ready stays false unless a later stage collects fresh evidence."
            ),
        },
        "executable": False,
        "wrote_database": False,
        "external_request": False,
        "scan": False,
        "note": COVERAGE_NOTE,
    }
