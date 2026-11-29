"""Offline stored-evidence coverage and in-memory scoring dry-run.

No persistence, no Solana RPC, no market HTTP, no scheduler. Missing fields stay
UNKNOWN / INSUFFICIENT_DATA. Historical classifications are not live signals.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    HolderAnalysis,
    LiquidityAnalysisRecord,
    MarketSnapshot,
    Narrative,
    OpportunityAssessment,
    Token,
    TokenNarrativeMatch,
    TokenRiskAssessment,
    TokenSecurityScan,
    WalletActivity,
)
from app.services.liquidity_analysis import analyze_liquidity
from app.services.opportunity_scoring import (
    INSUFFICIENT_DATA as OPP_INSUFFICIENT,
    LOW_CONFIDENCE as OPP_LOW_CONFIDENCE,
    SCORED as OPP_SCORED,
    assess_opportunity,
)
from app.services.risk_scoring import INSUFFICIENT_DATA, LOW_CONFIDENCE, classify_measurements, score_token_risk
from app.services.token_security import TokenSecurityResult
from app.services.trading_analysis import analyze_trading
from app.services.holder_analysis import HolderAnalysisResult
from app.services.wallet_analysis import WalletAnalysisResult, analyze_wallet_activity
from app.timeutil import as_utc

GATO_MINT = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"

AUTHORITY_KNOWN = {"VERIFIED_PRESENT", "VERIFIED_REVOKED"}
DEPLOYER_KNOWN = {"ESTIMATE", "VERIFIED_REVOKED"}


def _latest_map(session: Session, model, token_ids: list[int], time_col, id_col) -> dict[int, Any]:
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
    rows = session.scalars(select(model).where(id_col.in_(select(ranked.c.row_id).where(ranked.c.rn == 1)))).all()
    return {row.token_id: row for row in rows}


def security_result_from_scan(scan: TokenSecurityScan | None) -> TokenSecurityResult:
    result = TokenSecurityResult()
    if scan is None:
        result.findings.append("No stored mint/freeze scan. Authority remains UNKNOWN.")
        return result
    result.mint_authority = scan.mint_authority
    result.mint_authority_status = scan.mint_authority_status or "UNKNOWN"
    result.freeze_authority = scan.freeze_authority
    result.freeze_authority_status = scan.freeze_authority_status or "UNKNOWN"
    result.token_program = scan.token_program
    result.token_standard = scan.token_standard
    result.supply = scan.supply
    result.decimals = scan.decimals
    result.provider = scan.provider or "stored_row"
    result.source = "stored_token_security_scan"
    result.available = scan.mint_authority_status in AUTHORITY_KNOWN or bool(scan.token_program)
    if not result.available:
        result.findings.append("Stored scan does not contain verified mint authority.")
    return result


def holders_from_row(row: HolderAnalysis | None) -> HolderAnalysisResult:
    result = HolderAnalysisResult()
    if row is None:
        result.errors.append("No stored holder analysis.")
        return result
    result.top_holder_pct = row.top_holder_pct
    result.top5_pct = row.top5_pct
    result.top10_pct = row.top10_pct
    result.observed_accounts = row.observed_accounts
    result.concentration_status = row.concentration_status or "UNKNOWN"
    result.provider = row.provider or "stored_row"
    result.available = result.concentration_status != "UNKNOWN"
    if not result.available:
        result.errors.append("Stored holder concentration is UNKNOWN.")
    return result


def wallet_from_row(row: WalletActivity | None, security: TokenSecurityResult) -> WalletAnalysisResult:
    if row is None:
        return analyze_wallet_activity(security)
    result = WalletAnalysisResult()
    result.deployer_address = row.deployer_address
    result.deployer_status = row.deployer_status or "UNKNOWN"
    result.provider = row.provider or "stored_row"
    if result.deployer_status == "ESTIMATE":
        result.available = True
        result.risk_hint = 55
    elif result.deployer_status == "VERIFIED_REVOKED":
        result.available = True
        result.risk_hint = 15
    else:
        result.errors.append("Stored developer/deployer status is UNKNOWN.")
    return result


def _security_evidence_flags(
    settings: Settings,
    *,
    scan: TokenSecurityScan | None,
    holder: HolderAnalysis | None,
    wallet: WalletActivity | None,
    latest_liquidity: float | None,
    snapshot_count: int,
    has_buy_sell_or_volume: bool,
) -> dict[str, Any]:
    authorities = scan is not None and (scan.mint_authority_status or "UNKNOWN") in AUTHORITY_KNOWN
    holders = holder is not None and (holder.concentration_status or "UNKNOWN") != "UNKNOWN"
    liquidity = latest_liquidity is not None
    trading = snapshot_count >= 1 and has_buy_sell_or_volume
    deployer = False
    if wallet is not None and (wallet.deployer_status or "UNKNOWN") in DEPLOYER_KNOWN:
        deployer = True
    elif scan is not None and (scan.mint_authority_status or "UNKNOWN") in AUTHORITY_KNOWN:
        deployer = True
    weights = {
        "token_authorities": (authorities, settings.risk_weight_authorities, "VERIFIED"),
        "holder_concentration": (holders, settings.risk_weight_holders, "VERIFIED"),
        "liquidity_risk": (liquidity, settings.risk_weight_liquidity, "ESTIMATE"),
        "trading_behavior": (trading, settings.risk_weight_trading, "ESTIMATE"),
        "developer_activity": (deployer, settings.risk_weight_deployer, "ESTIMATE"),
    }
    completeness = 0.0
    confidence = 0.0
    missing: list[str] = []
    for name, (ok, weight, status) in weights.items():
        if ok:
            completeness += weight
            confidence += weight if status == "VERIFIED" else 0.5 * weight
        else:
            missing.append(name)
    completeness = round(completeness, 4)
    confidence = round(confidence, 4)
    classified = classify_measurements(
        settings,
        completeness=completeness,
        confidence=confidence,
        observed_risk=None,
        observed_risk_band=None,
    )
    enough_floors = completeness >= settings.security_min_completeness and confidence >= settings.security_min_confidence
    return {
        "authorities": authorities,
        "holders": holders,
        "liquidity": liquidity,
        "trading": trading,
        "developer": deployer,
        "completeness": completeness,
        "confidence": confidence,
        "enough_for_valid_assessment": enough_floors,
        "missing_categories": missing,
        "floor_status": classified.status,
        "classified_would_pass_floors": classified.status not in {INSUFFICIENT_DATA, LOW_CONFIDENCE},
    }


def historical_evidence_coverage(
    session: Session,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """SQL/ORM stored-row coverage. Does not score, persist, or call RPC."""

    now = as_utc(now) or datetime.now(timezone.utc)
    token_ids = list(session.scalars(select(Token.id)))
    total = len(token_ids)
    scans = _latest_map(session, TokenSecurityScan, token_ids, TokenSecurityScan.scanned_at, TokenSecurityScan.id)
    holders = _latest_map(session, HolderAnalysis, token_ids, HolderAnalysis.scanned_at, HolderAnalysis.id)
    wallets = _latest_map(session, WalletActivity, token_ids, WalletActivity.scanned_at, WalletActivity.id)
    risks = _latest_map(
        session, TokenRiskAssessment, token_ids, TokenRiskAssessment.scanned_at, TokenRiskAssessment.id
    )
    opps = _latest_map(
        session, OpportunityAssessment, token_ids, OpportunityAssessment.assessed_at, OpportunityAssessment.id
    )
    liq_rows = _latest_map(
        session, LiquidityAnalysisRecord, token_ids, LiquidityAnalysisRecord.scanned_at, LiquidityAnalysisRecord.id
    )
    narrative_ids = set(session.scalars(select(TokenNarrativeMatch.token_id).distinct()).all())
    ranked_snaps = (
        select(
            MarketSnapshot.token_id.label("token_id"),
            MarketSnapshot.liquidity_usd.label("liquidity_usd"),
            func.count(MarketSnapshot.id).over(partition_by=MarketSnapshot.token_id).label("snap_count"),
            func.sum(case((MarketSnapshot.liquidity_usd.is_not(None), 1), else_=0))
            .over(partition_by=MarketSnapshot.token_id)
            .label("liq_obs"),
            func.sum(
                case(
                    (
                        (MarketSnapshot.buys_24h.is_not(None))
                        | (MarketSnapshot.sells_24h.is_not(None))
                        | (MarketSnapshot.volume_24h.is_not(None))
                        | (MarketSnapshot.price_change_24h.is_not(None)),
                        1,
                    ),
                    else_=0,
                )
            )
            .over(partition_by=MarketSnapshot.token_id)
            .label("trade_n"),
            func.row_number()
            .over(
                partition_by=MarketSnapshot.token_id,
                order_by=(MarketSnapshot.recorded_at.desc(), MarketSnapshot.id.desc()),
            )
            .label("rn"),
        ).subquery()
    )
    snap_rows = session.execute(select(ranked_snaps).where(ranked_snaps.c.rn == 1)).all()
    snap_by: dict[int, tuple[int, Any, int, float | None, int]] = {}
    for row in snap_rows:
        snap_by[int(row.token_id)] = (
            int(row.snap_count or 0),
            None,
            int(row.liq_obs or 0),
            float(row.liquidity_usd) if row.liquidity_usd is not None else None,
            int(row.trade_n or 0),
        )

    missing_holder = 0
    missing_authority = 0
    missing_developer = 0
    missing_liquidity = 0
    enough_security = 0
    failing_floors = 0
    has_risk = 0
    insufficient_stored_risk = 0
    enough_opportunity = 0
    cannot_opportunity = 0
    snapshots_ge_2 = 0
    snapshots_ge_1 = 0
    usable_liq_obs = 0
    has_security_evidence = 0
    has_narrative = 0
    blockers: Counter[str] = Counter()
    opp_blockers: Counter[str] = Counter()

    for token_id in token_ids:
        scan = scans.get(token_id)
        holder = holders.get(token_id)
        wallet = wallets.get(token_id)
        n, _last, liq_n, last_liq, trade_n = snap_by.get(token_id, (0, None, 0, None, 0))
        liq_record = liq_rows.get(token_id)
        latest_liq = last_liq
        if latest_liq is None and liq_record is not None:
            latest_liq = liq_record.liquidity_usd
        flags = _security_evidence_flags(
            settings,
            scan=scan,
            holder=holder,
            wallet=wallet,
            latest_liquidity=latest_liq,
            snapshot_count=n,
            has_buy_sell_or_volume=trade_n > 0,
        )
        if not flags["holders"]:
            missing_holder += 1
            blockers["missing_holder_concentration"] += 1
        if not flags["authorities"]:
            missing_authority += 1
            blockers["missing_authority_information"] += 1
        if not flags["developer"]:
            missing_developer += 1
            blockers["missing_developer_activity"] += 1
        if not flags["liquidity"]:
            missing_liquidity += 1
            blockers["missing_liquidity_information"] += 1
        if flags["enough_for_valid_assessment"]:
            enough_security += 1
        else:
            failing_floors += 1
            blockers["failing_completeness_or_confidence_floor"] += 1
        risk = risks.get(token_id)
        if risk is not None:
            has_risk += 1
            classified = classify_measurements(
                settings,
                completeness=risk.completeness or 0.0,
                confidence=risk.confidence or 0.0,
                observed_risk=risk.observed_risk,
                observed_risk_band=risk.observed_risk_band,
                stored_risk_score=risk.risk_score,
                stored_risk_band=risk.risk_band,
            )
            if classified.status in {INSUFFICIENT_DATA, LOW_CONFIDENCE}:
                insufficient_stored_risk += 1
        if flags["authorities"] or flags["holders"] or flags["developer"]:
            has_security_evidence += 1
        if n >= 1:
            snapshots_ge_1 += 1
        if n >= 2:
            snapshots_ge_2 += 1
        if latest_liq is not None:
            usable_liq_obs += 1
        if token_id in narrative_ids:
            has_narrative += 1
        opp_ok = n >= 2 and latest_liq is not None
        # Opportunity scoring can still return INSUFFICIENT_DATA; this is historical *availability*.
        if opp_ok and (token_id in narrative_ids or risk is not None):
            enough_opportunity += 1
        else:
            cannot_opportunity += 1
            if n < 2:
                opp_blockers["insufficient_historical_snapshots"] += 1
            if latest_liq is None:
                opp_blockers["missing_liquidity_observation"] += 1
            if token_id not in narrative_ids:
                opp_blockers["missing_narrative_evidence"] += 1
            if risk is None and not flags["enough_for_valid_assessment"]:
                opp_blockers["missing_security_evidence"] += 1

    return {
        "tokens_total": total,
        "security": {
            "stored_assessments": has_risk,
            "enough_stored_evidence_for_valid_assessment": enough_security,
            "missing_holder_concentration": missing_holder,
            "missing_authority_information": missing_authority,
            "missing_developer_activity": missing_developer,
            "missing_liquidity_information": missing_liquidity,
            "failing_completeness_or_confidence_floor": failing_floors,
            "stored_assessments_below_floors": insufficient_stored_risk,
            "min_completeness": settings.security_min_completeness,
            "min_confidence": settings.security_min_confidence,
            "cannot_assess_reasons": dict(blockers),
            "note": (
                "Missing authority/holders/developer/liquidity is UNKNOWN, not low risk. "
                "enough_stored_evidence uses frozen 0.50/0.50 floors on reconstructed category availability. "
                "It is not a live RPC assessment and not a safety rating."
            ),
        },
        "opportunity": {
            "stored_evaluations": sum(1 for tid in token_ids if tid in opps),
            "tokens_with_at_least_one_snapshot": snapshots_ge_1,
            "tokens_with_at_least_two_snapshots": snapshots_ge_2,
            "tokens_with_usable_liquidity_observation": usable_liq_obs,
            "tokens_with_security_evidence": has_security_evidence,
            "tokens_with_narrative_evidence": has_narrative,
            "enough_historical_information_to_score": enough_opportunity,
            "cannot_evaluate_reliably": cannot_opportunity,
            "cannot_assess_reasons": dict(opp_blockers),
            "note": (
                "Historical snapshot availability is not current signal readiness. "
                "Do not promote stored labels to live BUY/SELL."
            ),
        },
        "wrote_database": False,
        "external_request": False,
        "scan": False,
    }


def dry_run_from_stored_evidence(
    session: Session,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """In-memory security + opportunity scoring from stored rows only.

    Does not commit. Does not call RPC or HTTP. scan_tokens is not used (RPC+persist).
    """

    now = as_utc(now) or datetime.now(timezone.utc)
    tokens = list(session.scalars(select(Token)).all())
    token_ids = [token.id for token in tokens]
    scans = _latest_map(session, TokenSecurityScan, token_ids, TokenSecurityScan.scanned_at, TokenSecurityScan.id)
    holders = _latest_map(session, HolderAnalysis, token_ids, HolderAnalysis.scanned_at, HolderAnalysis.id)
    wallets = _latest_map(session, WalletActivity, token_ids, WalletActivity.scanned_at, WalletActivity.id)
    risks = _latest_map(
        session, TokenRiskAssessment, token_ids, TokenRiskAssessment.scanned_at, TokenRiskAssessment.id
    )
    liq_rows = _latest_map(
        session, LiquidityAnalysisRecord, token_ids, LiquidityAnalysisRecord.scanned_at, LiquidityAnalysisRecord.id
    )
    match_rows = list(session.scalars(select(TokenNarrativeMatch)).all())
    matches_by: dict[int, list[TokenNarrativeMatch]] = defaultdict(list)
    narrative_ids = {row.narrative_id for row in match_rows}
    for row in match_rows:
        matches_by[row.token_id].append(row)
    narratives = {}
    if narrative_ids:
        narratives = {
            item.id: item
            for item in session.scalars(select(Narrative).where(Narrative.id.in_(list(narrative_ids)))).all()
        }
    snaps_by: dict[int, list[MarketSnapshot]] = defaultdict(list)
    for snap in session.scalars(select(MarketSnapshot).order_by(MarketSnapshot.recorded_at.asc(), MarketSnapshot.id.asc())):
        snaps_by[snap.token_id].append(snap)

    security_status: Counter[str] = Counter()
    opportunity_status: Counter[str] = Counter()
    opportunity_labels: Counter[str] = Counter()
    security_assessable = 0
    opportunity_assessable = 0
    unknown_preserved = 0
    insufficient_preserved = 0

    for token in tokens:
        snaps = snaps_by.get(token.id, [])
        security = security_result_from_scan(scans.get(token.id))
        holder = holders_from_row(holders.get(token.id))
        wallet = wallet_from_row(wallets.get(token.id), security)
        liquidity = analyze_liquidity(token, snaps, now=now)
        trading = analyze_trading(snaps)
        scored = score_token_risk(settings, security, holder, liquidity, trading, wallet)
        security_status[scored.status] += 1
        if scored.status in {INSUFFICIENT_DATA, LOW_CONFIDENCE}:
            insufficient_preserved += 1
        if any(item.status == "UNKNOWN" for item in scored.categories):
            unknown_preserved += 1
        if (
            scored.completeness >= settings.security_min_completeness
            and scored.confidence >= settings.security_min_confidence
        ):
            security_assessable += 1
        pairs = [(row, narratives.get(row.narrative_id)) for row in matches_by.get(token.id, [])]
        opp = assess_opportunity(
            settings,
            token,
            snaps,
            pairs,
            risks.get(token.id),
            liq_rows.get(token.id),
        )
        opportunity_status[opp.status] += 1
        opportunity_labels[opp.ranking_label] += 1
        if opp.status == OPP_SCORED:
            opportunity_assessable += 1
        elif opp.status in {OPP_INSUFFICIENT, OPP_LOW_CONFIDENCE}:
            insufficient_preserved += 1

    gato = next((token for token in tokens if token.token_address == GATO_MINT), None)
    return {
        "tokens_considered": len(tokens),
        "security": {
            "assessable_at_frozen_floors": security_assessable,
            "status_counts": dict(security_status),
            "rpc_scan_tokens_skipped": True,
            "blocker": (
                "scan_tokens requires SolanaRpcClient and persists IntelligenceScan/"
                "TokenRiskAssessment rows. Dry-run used stored scans/holders/wallets plus "
                "snapshot liquidity/trading only."
            ),
        },
        "opportunity": {
            "assessable_scored": opportunity_assessable,
            "status_counts": dict(opportunity_status),
            "ranking_label_counts": dict(opportunity_labels),
            "persisted": False,
        },
        "unknown_or_insufficient_preserved": unknown_preserved + insufficient_preserved,
        "gato_present": gato is not None,
        "gato_token_id": gato.id if gato is not None else None,
        "wrote_database": False,
        "external_request": False,
        "scan": False,
        "note": (
            "In-memory dry-run on stored evidence. Results are not current trading signals. "
            "UNKNOWN and INSUFFICIENT_DATA are preserved. No assessment rows were written."
        ),
    }
