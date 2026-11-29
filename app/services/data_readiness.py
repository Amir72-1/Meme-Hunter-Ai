"""Read-only collection and data-readiness reports. Does not rewrite history."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import (
    DiscoveryScan,
    HistoricalEvaluation,
    MarketSnapshot,
    OpportunityAssessment,
    PointInTimeCandidate,
    PointInTimeRun,
    QualityHistoricalEvaluation,
    Token,
    TokenNarrativeMatch,
    TokenRiskAssessment,
    TokenSecurityScan,
)
from app.services.discovery_recovery import (
    FAILURE_STATUSES,
    collection_continuity,
    consecutive_failures,
)
from app.services.discovery_scheduler import DiscoveryScheduler, get_scheduler
from app.services.historical_evaluation import valuation_usd
from app.services.opportunity_scoring import HIGH_OPPORTUNITY, SCORED
from app.timeutil import as_utc, utc_now

OBSERVATION_THRESHOLDS = (2, 5, 10, 20, 50, 100)
HISTORY_DAY_THRESHOLDS = (1, 3, 7, 14)
COMPLETED = "completed"
FAILED = "failed"
READINESS_DETAIL_CORE = "core"
READINESS_DETAIL_FULL = "full"
READINESS_DETAIL_INTERVALS = "intervals"


def normalize_readiness_detail(detail: str | None) -> str:
    value = (detail or READINESS_DETAIL_FULL).strip().lower()
    if value in {READINESS_DETAIL_CORE, READINESS_DETAIL_FULL, READINESS_DETAIL_INTERVALS}:
        return value
    return READINESS_DETAIL_FULL


def missing_pct(missing: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(missing / total, 6)


def history_span_days(first: datetime | None, last: datetime | None) -> float | None:
    if first is None or last is None or last < first:
        return None
    return round((last - first).total_seconds() / 86400.0, 6)


def g3_exclusion_breakdown(
    rows: list[dict],
    *,
    min_confidence: float,
    min_completeness: float,
    high_threshold: float,
) -> dict:
    """Explain why G2 (or G1) rows are not G3. Does not change thresholds."""
    total = len(rows)
    g2 = [item for item in rows if item.get("in_g2")]
    g3 = [item for item in rows if item.get("in_g3")]
    reasons: Counter[str] = Counter()
    for item in g2:
        if item.get("in_g3"):
            continue
        if item.get("opportunity_status") != SCORED:
            reasons["not_scored"] += 1
        if item.get("ranking_label") != HIGH_OPPORTUNITY:
            reasons["not_high_opportunity"] += 1
        conf = item.get("confidence")
        if conf is None or conf < min_confidence:
            reasons["confidence_below_floor"] += 1
        comp = item.get("completeness")
        if comp is None or comp < min_completeness:
            reasons["completeness_below_floor"] += 1
        score = item.get("opportunity_score")
        if score is None or score < high_threshold:
            reasons["score_below_high_threshold"] += 1
    status_labels = Counter(
        (item.get("opportunity_status"), item.get("ranking_label")) for item in g2
    )
    return {
        "denominator": "point_in_time_candidates on the latest run (as-of-T reconstruction). Not live ranking.",
        "candidates": total,
        "g2_count": len(g2),
        "g3_count": len(g3),
        "g3_eligible": len(g3) > 0,
        "insufficient_g3": len(g3) < 30,
        "exclusion_reason_counts": dict(reasons),
        "g2_status_label_counts": {
            f"{status or 'none'}|{label or 'none'}": count for (status, label), count in status_labels.items()
        },
        "thresholds_frozen": {
            "min_confidence": min_confidence,
            "min_completeness": min_completeness,
            "high_opportunity": high_threshold,
        },
        "note": (
            "G3 requires G2 plus as-of-T SCORED and HIGH_OPPORTUNITY. "
            "Thresholds are not relaxed. Empty G3 is a coverage result, not a bug to patch by lowering floors."
        ),
    }


def _ordered(snaps: list[MarketSnapshot]) -> list[MarketSnapshot]:
    return sorted(
        [item for item in snaps if as_utc(item.recorded_at) is not None],
        key=lambda item: (as_utc(item.recorded_at), item.id or 0),
    )


def build_readiness_report(
    session: Session,
    settings: Settings | None = None,
    scheduler: DiscoveryScheduler | None = None,
    *,
    now: datetime | None = None,
    detail: str | None = None,
) -> dict:
    settings = settings or get_settings()
    scheduler = scheduler or get_scheduler()
    now = as_utc(now) or utc_now()
    from app.data_protection import database_identity
    from app.services.sqlite_backup import last_successful_backup, latest_backup_status

    include_intervals = normalize_readiness_detail(detail) != "core"
    snap = _sql_snapshot_readiness(
        session,
        now=now,
        stale_hours=settings.quality_stale_hours,
        include_interval_histograms=include_intervals,
    )
    token_n = int(session.scalar(select(func.count(Token.id))) or 0)
    discovery_scans = list(
        session.scalars(select(DiscoveryScan).order_by(DiscoveryScan.started_at.desc(), DiscoveryScan.id.desc())).all()
    )
    risk_tokens = int(session.scalar(select(func.count(func.distinct(TokenRiskAssessment.token_id)))) or 0)
    security_tokens = int(session.scalar(select(func.count(func.distinct(TokenSecurityScan.token_id)))) or 0)
    narrative_tokens = int(session.scalar(select(func.count(func.distinct(TokenNarrativeMatch.token_id)))) or 0)
    narrative_rows = int(session.scalar(select(func.count(TokenNarrativeMatch.id))) or 0)
    opp_status, opp_labels, opp_scored_high, opp_tokens = _sql_latest_opportunity_counts(session)
    historical_evals = list(session.scalars(select(HistoricalEvaluation).order_by(HistoricalEvaluation.id)).all())
    quality_evals = list(session.scalars(select(QualityHistoricalEvaluation).order_by(QualityHistoricalEvaluation.id)).all())
    pit_run = session.scalar(select(PointInTimeRun).order_by(PointInTimeRun.id.desc()).limit(1))
    pit_candidates = list(session.scalars(select(PointInTimeCandidate)).all())
    continuity = collection_continuity(
        discovery_scans,
        [],
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
    )
    continuity["calendar_span_days"] = snap["duration_days"]
    continuity["earliest_snapshot_at"] = snap["first_at"].isoformat() if snap["first_at"] else None
    continuity["latest_snapshot_at"] = snap["last_at"].isoformat() if snap["last_at"] else None
    if snap["last_at"] is not None:
        continuity["latest_snapshot_age_minutes"] = round(
            max((now - snap["last_at"]).total_seconds() / 60.0, 0.0), 6
        )
    continuity["snapshots_per_utc_day"] = snap["snapshots_per_utc_day"]
    pit_rows = pit_candidates
    if pit_run is not None:
        pit_rows = [item for item in pit_candidates if item.run_id == pit_run.id]
    g3 = g3_exclusion_breakdown(
        [
            {
                "in_g2": bool(item.in_g2),
                "in_g3": bool(item.in_g3),
                "opportunity_status": item.opportunity_status,
                "ranking_label": item.ranking_label,
                "confidence": item.confidence,
                "completeness": item.completeness,
                "opportunity_score": item.opportunity_score,
            }
            for item in pit_rows
        ],
        min_confidence=settings.opportunity_min_confidence,
        min_completeness=settings.opportunity_min_completeness,
        high_threshold=settings.opportunity_high_threshold,
    )
    g3["latest_point_in_time_run_id"] = pit_run.id if pit_run else None
    health = collection_health(
        discovery_scans,
        last_snapshot_at=snap["last_at"],
        scheduler=scheduler,
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
        snapshot_count=snap["snap_n"],
        tokens_with_history=snap["tokens_with_history"],
        database_identity=database_identity(settings.database_url),
        last_successful_backup=last_successful_backup(session),
        last_backup=latest_backup_status(session),
        collection_gaps={
            "longest_gap_between_completed_scans_minutes": continuity.get(
                "longest_gap_between_completed_scans_minutes"
            ),
            "longest_gap": continuity.get("longest_gap"),
            "median_gap_between_completed_scans_minutes": continuity.get(
                "median_gap_between_completed_scans_minutes"
            ),
            "failed_scans_total": continuity.get("failed_scans_total"),
            "interrupted_scans_total": continuity.get("interrupted_scans_total"),
        },
    )
    return {
        "status": "ok",
        "generated_at": now.isoformat(),
        "paper_trading_only": True,
        "note": (
            "Read-only data-readiness report. Null liquidity is not treated as zero. "
            "Not a trading signal. Historical evaluation, quality, and point-in-time rows are not rewritten."
        ),
        "coverage": {
            "tokens": token_n,
            "snapshots": snap["snap_n"],
            "earliest_snapshot_at": snap["first_at"].isoformat() if snap["first_at"] else None,
            "latest_snapshot_at": snap["last_at"].isoformat() if snap["last_at"] else None,
            "collection_duration_days": snap["duration_days"],
            "denominator": "All stored tokens and market_snapshots.",
        },
        "observation_counts": {
            **snap["obs_counts"],
            "tokens_denominator": token_n,
            "note": "Counts of tokens with at least N timestamped snapshots.",
        },
        "history_span": {
            **snap["day_counts"],
            "tokens_denominator": token_n,
            "note": "Span is last_snapshot minus first_snapshot per token, in days.",
        },
        "snapshot_intervals": {
            "consecutive_gaps": snap["gap_n"],
            "median_gap_minutes": snap["median_gap"],
            "min_gap_minutes": snap["min_gap"],
            "max_gap_minutes": snap["max_gap"],
            "buckets": snap["interval_buckets"],
            "expected_interval_minutes": settings.auto_discovery_interval_minutes,
            "denominator": "Consecutive snapshot pairs per token with increasing timestamps.",
            "computed": bool(snap.get("intervals_computed", True)),
            "detail": normalize_readiness_detail(detail),
            "note": snap.get("interval_note")
            or "Consecutive snapshot-pair histograms. Null gaps stay unmeasured.",
        },
        "liquidity": {
            "total_observations": snap["snap_n"],
            "missing": snap["missing_liq"],
            "non_null": snap["snap_n"] - snap["missing_liq"],
            "missing_pct": missing_pct(snap["missing_liq"], snap["snap_n"]),
            "by_utc_date": snap["liq_by_day"],
            "note": "Missing liquidity stays null and is never treated as zero.",
        },
        "valuation": {
            "total_observations": snap["snap_n"],
            "missing": snap["missing_val"],
            "non_null": snap["snap_n"] - snap["missing_val"],
            "missing_pct": missing_pct(snap["missing_val"], snap["snap_n"]),
            "by_utc_date": snap["val_by_day"],
            "note": "Missing means no usable market cap or FDV (same rule as historical evaluation).",
        },
        "stale_snapshots": {
            "tokens_with_last_print_older_than_hours": settings.quality_stale_hours,
            "stale_token_count": snap["stale_tokens"],
            "tokens_denominator": token_n,
            "stale_pct": missing_pct(snap["stale_tokens"], token_n),
            "as_of": now.isoformat(),
        },
        "pair_changes": {
            "tokens_with_multiple_pairs": snap["pair_change_tokens"],
            "consecutive_pair_change_events": snap["pair_change_events"],
            "tokens_denominator": token_n,
            "token_pct": missing_pct(snap["pair_change_tokens"], token_n),
            "consecutive_events_computed": bool(snap.get("intervals_computed", True)),
        },
        "security": {
            "tokens_denominator": token_n,
            "tokens_with_risk_assessment": risk_tokens,
            "tokens_with_security_scan": security_tokens,
            "risk_coverage_pct": missing_pct(risk_tokens, token_n),
            "scan_coverage_pct": missing_pct(security_tokens, token_n),
            "note": "Coverage is presence of any stored row, not a safety rating.",
        },
        "narratives": {
            "tokens_denominator": token_n,
            "tokens_with_match": narrative_tokens,
            "match_rows": narrative_rows,
            "coverage_pct": missing_pct(narrative_tokens, token_n),
        },
        "opportunity_classifications": {
            "tokens_with_assessment": opp_tokens,
            "tokens_denominator": token_n,
            "latest_status": dict(opp_status),
            "latest_ranking_label": dict(opp_labels),
            "scored_high_opportunity": opp_scored_high,
            "note": "Latest stored opportunity_assessments only. These are not as-of-T G3 labels.",
        },
        "g3": g3,
        "collection_health": health,
        "collection_continuity": continuity,
        "preserved_records": {
            "historical_evaluations": [
                {"id": row.id, "horizon": row.horizon, "outcomes_measured": row.outcomes_measured}
                for row in historical_evals
            ],
            "quality_historical_evaluations": [
                {"id": row.id, "horizon": row.horizon, "outcomes_measured": row.outcomes_measured}
                for row in quality_evals
            ],
            "note": "Listed for comparison only. This report does not rewrite those rows.",
        },
        "repeat_phase6_when": {
            "min_collection_days": 14,
            "min_tokens_with_7_days": 100,
            "min_holdout_days_after_purge": 7,
            "g3_measured_holdout_min": 30,
            "note": (
                "Repeat Phase 6 after ~14 days of continuous 15-minute collection, "
                "with a 48h research / 90-minute purge / remaining holdout, and only if "
                "as-of-T SCORED+HIGH_OPPORTUNITY (G3) can populate without lowering floors."
            ),
        },
    }


def _sql_latest_opportunity_counts(session: Session) -> tuple[Counter, Counter, int, int]:
    ranked = (
        select(
            OpportunityAssessment.token_id.label("token_id"),
            OpportunityAssessment.status.label("status"),
            OpportunityAssessment.ranking_label.label("ranking_label"),
            func.row_number()
            .over(
                partition_by=OpportunityAssessment.token_id,
                order_by=(OpportunityAssessment.assessed_at.desc(), OpportunityAssessment.id.desc()),
            )
            .label("rn"),
        )
        .subquery()
    )
    rows = session.execute(select(ranked.c.status, ranked.c.ranking_label).where(ranked.c.rn == 1)).all()
    status = Counter(row.status for row in rows)
    labels = Counter(row.ranking_label for row in rows)
    scored_high = sum(1 for row in rows if row.status == SCORED and row.ranking_label == HIGH_OPPORTUNITY)
    return status, labels, scored_high, len(rows)


def _stamp(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return as_utc(value)


def _sql_snapshot_readiness(
    session: Session,
    *,
    now: datetime,
    stale_hours: float,
    include_interval_histograms: bool = True,
) -> dict:
    snap_n, tokens_with_history, first_at, last_at = session.execute(
        select(
            func.count(MarketSnapshot.id),
            func.count(func.distinct(MarketSnapshot.token_id)),
            func.min(MarketSnapshot.recorded_at),
            func.max(MarketSnapshot.recorded_at),
        )
    ).one()
    snap_n = int(snap_n or 0)
    first_at = _stamp(first_at)
    last_at = _stamp(last_at)
    counts = dict(
        session.execute(
            select(MarketSnapshot.token_id, func.count(MarketSnapshot.id)).group_by(MarketSnapshot.token_id)
        ).all()
    )
    obs_counts = {f"at_least_{n}": 0 for n in OBSERVATION_THRESHOLDS}
    for count in counts.values():
        for threshold in OBSERVATION_THRESHOLDS:
            if int(count) >= threshold:
                obs_counts[f"at_least_{threshold}"] += 1
    spans = session.execute(
        select(
            func.min(MarketSnapshot.recorded_at),
            func.max(MarketSnapshot.recorded_at),
        ).group_by(MarketSnapshot.token_id)
    ).all()
    day_counts = {f"at_least_{n}_days": 0 for n in HISTORY_DAY_THRESHOLDS}
    stale_cutoff = now - timedelta(hours=stale_hours)
    stale_tokens = 0
    for first, last in spans:
        span = history_span_days(_stamp(first), _stamp(last))
        for threshold in HISTORY_DAY_THRESHOLDS:
            if span is not None and span >= threshold:
                day_counts[f"at_least_{threshold}_days"] += 1
        last_aware = _stamp(last)
        if last_aware is not None and last_aware < stale_cutoff:
            stale_tokens += 1
    missing_liq = int(
        session.scalar(select(func.count(MarketSnapshot.id)).where(MarketSnapshot.liquidity_usd.is_(None))) or 0
    )
    missing_val = int(
        session.scalar(
            select(func.count(MarketSnapshot.id)).where(
                (MarketSnapshot.market_cap.is_(None) | (MarketSnapshot.market_cap <= 0))
                & (MarketSnapshot.fdv.is_(None) | (MarketSnapshot.fdv <= 0))
            )
        )
        or 0
    )
    day_rows = session.execute(
        select(
            func.date(MarketSnapshot.recorded_at),
            func.count(MarketSnapshot.id),
            func.sum(case((MarketSnapshot.liquidity_usd.is_(None), 1), else_=0)),
            func.sum(
                case(
                    (
                        (MarketSnapshot.market_cap.is_(None) | (MarketSnapshot.market_cap <= 0))
                        & (MarketSnapshot.fdv.is_(None) | (MarketSnapshot.fdv <= 0)),
                        1,
                    ),
                    else_=0,
                )
            ),
        ).group_by(func.date(MarketSnapshot.recorded_at))
    ).all()
    liq_by_day = []
    val_by_day = []
    snapshots_per_utc_day = []
    for day, total, miss_l, miss_v in sorted(day_rows, key=lambda item: str(item[0] or "unknown")):
        day_s = str(day or "unknown")
        total_i = int(total or 0)
        miss_l_i = int(miss_l or 0)
        miss_v_i = int(miss_v or 0)
        snapshots_per_utc_day.append({"date": day_s, "snapshots": total_i})
        liq_by_day.append(
            {
                "date": day_s,
                "total": total_i,
                "missing_liquidity": miss_l_i,
                "missing_pct": missing_pct(miss_l_i, total_i),
            }
        )
        val_by_day.append(
            {
                "date": day_s,
                "total": total_i,
                "missing_valuation": miss_v_i,
                "missing_pct": missing_pct(miss_v_i, total_i),
            }
        )
    pair_change_tokens = int(
        session.scalar(
            select(func.count()).select_from(
                select(MarketSnapshot.token_id)
                .group_by(MarketSnapshot.token_id)
                .having(func.count(func.distinct(func.coalesce(MarketSnapshot.pair_address, ""))) > 1)
                .subquery()
            )
        )
        or 0
    )
    if not include_interval_histograms:
        empty_buckets = {
            "le_5_min": None,
            "gt_5_le_20_min": None,
            "gt_20_le_40_min": None,
            "gt_40_le_120_min": None,
            "gt_120_min": None,
        }
        return {
            "snap_n": snap_n,
            "tokens_with_history": int(tokens_with_history or 0),
            "first_at": first_at,
            "last_at": last_at,
            "duration_days": history_span_days(first_at, last_at),
            "obs_counts": obs_counts,
            "day_counts": day_counts,
            "stale_tokens": stale_tokens,
            "missing_liq": missing_liq,
            "missing_val": missing_val,
            "liq_by_day": liq_by_day,
            "val_by_day": val_by_day,
            "snapshots_per_utc_day": snapshots_per_utc_day,
            "gap_n": None,
            "median_gap": None,
            "min_gap": None,
            "max_gap": None,
            "interval_buckets": empty_buckets,
            "pair_change_tokens": pair_change_tokens,
            "pair_change_events": None,
            "intervals_computed": False,
            "interval_note": (
                "Interval histograms deferred. Request GET /api/v1/readiness or "
                "?detail=intervals for consecutive-gap buckets. Default (no detail) stays full."
            ),
        }
    ranked = (
        select(
            MarketSnapshot.token_id.label("token_id"),
            MarketSnapshot.recorded_at.label("recorded_at"),
            MarketSnapshot.pair_address.label("pair_address"),
            func.lag(MarketSnapshot.recorded_at)
            .over(partition_by=MarketSnapshot.token_id, order_by=(MarketSnapshot.recorded_at, MarketSnapshot.id))
            .label("prev_at"),
            func.lag(MarketSnapshot.pair_address)
            .over(partition_by=MarketSnapshot.token_id, order_by=(MarketSnapshot.recorded_at, MarketSnapshot.id))
            .label("prev_pair"),
        ).subquery()
    )
    gap_rows = session.execute(
        select(ranked.c.recorded_at, ranked.c.prev_at).where(ranked.c.prev_at.is_not(None))
    ).all()
    gaps: list[float] = []
    for recorded_at, prev_at in gap_rows:
        start = _stamp(prev_at)
        end = _stamp(recorded_at)
        if start and end and end > start:
            gaps.append((end - start).total_seconds() / 60.0)
    pair_change_events = int(
        session.scalar(
            select(func.count())
            .select_from(ranked)
            .where(
                ranked.c.prev_pair.is_not(None),
                func.coalesce(ranked.c.pair_address, "") != func.coalesce(ranked.c.prev_pair, ""),
            )
        )
        or 0
    )
    interval_buckets = {
        "le_5_min": sum(1 for gap in gaps if gap <= 5),
        "gt_5_le_20_min": sum(1 for gap in gaps if 5 < gap <= 20),
        "gt_20_le_40_min": sum(1 for gap in gaps if 20 < gap <= 40),
        "gt_40_le_120_min": sum(1 for gap in gaps if 40 < gap <= 120),
        "gt_120_min": sum(1 for gap in gaps if gap > 120),
    }
    return {
        "snap_n": snap_n,
        "tokens_with_history": int(tokens_with_history or 0),
        "first_at": first_at,
        "last_at": last_at,
        "duration_days": history_span_days(first_at, last_at),
        "obs_counts": obs_counts,
        "day_counts": day_counts,
        "stale_tokens": stale_tokens,
        "missing_liq": missing_liq,
        "missing_val": missing_val,
        "liq_by_day": liq_by_day,
        "val_by_day": val_by_day,
        "snapshots_per_utc_day": snapshots_per_utc_day,
        "gap_n": len(gaps),
        "median_gap": round(median(gaps), 6) if gaps else None,
        "min_gap": round(min(gaps), 6) if gaps else None,
        "max_gap": round(max(gaps), 6) if gaps else None,
        "interval_buckets": interval_buckets,
        "pair_change_tokens": pair_change_tokens,
        "pair_change_events": pair_change_events,
        "intervals_computed": True,
        "interval_note": "Consecutive snapshot-pair histograms. Null gaps stay unmeasured.",
    }


def assemble_readiness(
    *,
    tokens: list[Token],
    snapshots: list[MarketSnapshot],
    discovery_scans: list[DiscoveryScan],
    risk_rows: list[TokenRiskAssessment],
    security_scans: list[TokenSecurityScan],
    narrative_matches: list[TokenNarrativeMatch],
    opportunities: list[OpportunityAssessment],
    historical_evals: list[HistoricalEvaluation],
    quality_evals: list[QualityHistoricalEvaluation],
    pit_run: PointInTimeRun | None,
    pit_candidates: list[PointInTimeCandidate],
    settings: Settings,
    scheduler: DiscoveryScheduler,
    now: datetime,
    database_identity: dict | None = None,
    last_successful_backup: dict | None = None,
    last_backup: dict | None = None,
) -> dict:
    by_token: dict[int, list[MarketSnapshot]] = defaultdict(list)
    for snap in snapshots:
        by_token[snap.token_id].append(snap)

    stamps = [as_utc(item.recorded_at) for item in snapshots if as_utc(item.recorded_at)]
    first_at = min(stamps) if stamps else None
    last_at = max(stamps) if stamps else None
    duration_days = history_span_days(first_at, last_at)
    token_n = len(tokens)
    snap_n = len(snapshots)

    obs_counts: dict[str, int] = {f"at_least_{n}": 0 for n in OBSERVATION_THRESHOLDS}
    day_counts: dict[str, int] = {f"at_least_{n}_days": 0 for n in HISTORY_DAY_THRESHOLDS}
    stale_hours = settings.quality_stale_hours
    stale_tokens = 0
    pair_change_tokens = 0
    pair_change_events = 0
    gaps: list[float] = []
    missing_liq = 0
    missing_val = 0
    liq_by_day: dict[str, dict[str, int]] = {}

    for token in tokens:
        ordered = _ordered(by_token.get(token.id, []))
        count = len(ordered)
        for threshold in OBSERVATION_THRESHOLDS:
            if count >= threshold:
                obs_counts[f"at_least_{threshold}"] += 1
        if ordered:
            span = history_span_days(as_utc(ordered[0].recorded_at), as_utc(ordered[-1].recorded_at))
            for threshold in HISTORY_DAY_THRESHOLDS:
                if span is not None and span >= threshold:
                    day_counts[f"at_least_{threshold}_days"] += 1
            last = as_utc(ordered[-1].recorded_at)
            if last is not None and now - last > timedelta(hours=stale_hours):
                stale_tokens += 1
            pairs = [(item.pair_address or "") for item in ordered]
            if len(set(pairs)) > 1:
                pair_change_tokens += 1
            pair_change_events += sum(1 for a, b in zip(pairs, pairs[1:]) if a != b)
            for prev, nxt in zip(ordered, ordered[1:]):
                start = as_utc(prev.recorded_at)
                end = as_utc(nxt.recorded_at)
                if start and end and end > start:
                    gaps.append((end - start).total_seconds() / 60.0)

    for snap in snapshots:
        if snap.liquidity_usd is None:
            missing_liq += 1
        if valuation_usd(snap) is None:
            missing_val += 1
        stamp = as_utc(snap.recorded_at)
        day = stamp.date().isoformat() if stamp else "unknown"
        bucket = liq_by_day.setdefault(day, {"total": 0, "missing_liquidity": 0, "missing_valuation": 0})
        bucket["total"] += 1
        if snap.liquidity_usd is None:
            bucket["missing_liquidity"] += 1
        if valuation_usd(snap) is None:
            bucket["missing_valuation"] += 1

    interval_buckets = {
        "le_5_min": sum(1 for gap in gaps if gap <= 5),
        "gt_5_le_20_min": sum(1 for gap in gaps if 5 < gap <= 20),
        "gt_20_le_40_min": sum(1 for gap in gaps if 20 < gap <= 40),
        "gt_40_le_120_min": sum(1 for gap in gaps if 40 < gap <= 120),
        "gt_120_min": sum(1 for gap in gaps if gap > 120),
    }

    tokens_with_risk = {row.token_id for row in risk_rows}
    tokens_with_security_scan = {row.token_id for row in security_scans}
    tokens_with_narrative = {row.token_id for row in narrative_matches}
    latest_opp: dict[int, OpportunityAssessment] = {}
    for row in sorted(opportunities, key=lambda item: (as_utc(item.assessed_at) or now, item.id or 0)):
        latest_opp[row.token_id] = row
    opp_labels = Counter(row.ranking_label for row in latest_opp.values())
    opp_status = Counter(row.status for row in latest_opp.values())

    pit_rows = pit_candidates
    if pit_run is not None:
        pit_rows = [item for item in pit_candidates if item.run_id == pit_run.id]
    g3 = g3_exclusion_breakdown(
        [
            {
                "in_g2": bool(item.in_g2),
                "in_g3": bool(item.in_g3),
                "opportunity_status": item.opportunity_status,
                "ranking_label": item.ranking_label,
                "confidence": item.confidence,
                "completeness": item.completeness,
                "opportunity_score": item.opportunity_score,
            }
            for item in pit_rows
        ],
        min_confidence=settings.opportunity_min_confidence,
        min_completeness=settings.opportunity_min_completeness,
        high_threshold=settings.opportunity_high_threshold,
    )
    g3["latest_point_in_time_run_id"] = pit_run.id if pit_run else None

    continuity = collection_continuity(
        discovery_scans,
        snapshots,
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
    )
    snapshot_token_ids = {item.token_id for item in snapshots if item.token_id is not None}
    health = collection_health(
        discovery_scans,
        last_snapshot_at=last_at,
        scheduler=scheduler,
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
        snapshot_count=snap_n,
        tokens_with_history=len(snapshot_token_ids),
        database_identity=database_identity,
        last_successful_backup=last_successful_backup,
        last_backup=last_backup,
        collection_gaps={
            "longest_gap_between_completed_scans_minutes": continuity.get(
                "longest_gap_between_completed_scans_minutes"
            ),
            "longest_gap": continuity.get("longest_gap"),
            "median_gap_between_completed_scans_minutes": continuity.get(
                "median_gap_between_completed_scans_minutes"
            ),
            "failed_scans_total": continuity.get("failed_scans_total"),
            "interrupted_scans_total": continuity.get("interrupted_scans_total"),
        },
    )

    return {
        "status": "ok",
        "generated_at": now.isoformat(),
        "paper_trading_only": True,
        "note": (
            "Read-only data-readiness report. Null liquidity is not treated as zero. "
            "Not a trading signal. Historical evaluation, quality, and point-in-time rows are not rewritten."
        ),
        "coverage": {
            "tokens": token_n,
            "snapshots": snap_n,
            "earliest_snapshot_at": first_at.isoformat() if first_at else None,
            "latest_snapshot_at": last_at.isoformat() if last_at else None,
            "collection_duration_days": duration_days,
            "denominator": "All stored tokens and market_snapshots.",
        },
        "observation_counts": {
            **obs_counts,
            "tokens_denominator": token_n,
            "note": "Counts of tokens with at least N timestamped snapshots.",
        },
        "history_span": {
            **day_counts,
            "tokens_denominator": token_n,
            "note": "Span is last_snapshot minus first_snapshot per token, in days.",
        },
        "snapshot_intervals": {
            "consecutive_gaps": len(gaps),
            "median_gap_minutes": round(median(gaps), 6) if gaps else None,
            "min_gap_minutes": round(min(gaps), 6) if gaps else None,
            "max_gap_minutes": round(max(gaps), 6) if gaps else None,
            "buckets": interval_buckets,
            "expected_interval_minutes": settings.auto_discovery_interval_minutes,
            "denominator": "Consecutive snapshot pairs per token with increasing timestamps.",
        },
        "liquidity": {
            "total_observations": snap_n,
            "missing": missing_liq,
            "non_null": snap_n - missing_liq,
            "missing_pct": missing_pct(missing_liq, snap_n),
            "by_utc_date": [
                {
                    "date": day,
                    "total": bucket["total"],
                    "missing_liquidity": bucket["missing_liquidity"],
                    "missing_pct": missing_pct(bucket["missing_liquidity"], bucket["total"]),
                }
                for day, bucket in sorted(liq_by_day.items())
            ],
            "note": "Missing liquidity stays null and is never treated as zero.",
        },
        "valuation": {
            "total_observations": snap_n,
            "missing": missing_val,
            "non_null": snap_n - missing_val,
            "missing_pct": missing_pct(missing_val, snap_n),
            "by_utc_date": [
                {
                    "date": day,
                    "total": bucket["total"],
                    "missing_valuation": bucket["missing_valuation"],
                    "missing_pct": missing_pct(bucket["missing_valuation"], bucket["total"]),
                }
                for day, bucket in sorted(liq_by_day.items())
            ],
            "note": "Missing means no usable market cap or FDV (same rule as historical evaluation).",
        },
        "stale_snapshots": {
            "tokens_with_last_print_older_than_hours": stale_hours,
            "stale_token_count": stale_tokens,
            "tokens_denominator": token_n,
            "stale_pct": missing_pct(stale_tokens, token_n),
            "as_of": now.isoformat(),
        },
        "pair_changes": {
            "tokens_with_multiple_pairs": pair_change_tokens,
            "consecutive_pair_change_events": pair_change_events,
            "tokens_denominator": token_n,
            "token_pct": missing_pct(pair_change_tokens, token_n),
        },
        "security": {
            "tokens_denominator": token_n,
            "tokens_with_risk_assessment": len(tokens_with_risk),
            "tokens_with_security_scan": len(tokens_with_security_scan),
            "risk_coverage_pct": missing_pct(len(tokens_with_risk), token_n),
            "scan_coverage_pct": missing_pct(len(tokens_with_security_scan), token_n),
            "note": "Coverage is presence of any stored row, not a safety rating.",
        },
        "narratives": {
            "tokens_denominator": token_n,
            "tokens_with_match": len(tokens_with_narrative),
            "match_rows": len(narrative_matches),
            "coverage_pct": missing_pct(len(tokens_with_narrative), token_n),
        },
        "opportunity_classifications": {
            "tokens_with_assessment": len(latest_opp),
            "tokens_denominator": token_n,
            "latest_status": dict(opp_status),
            "latest_ranking_label": dict(opp_labels),
            "scored_high_opportunity": sum(
                1
                for row in latest_opp.values()
                if row.status == SCORED and row.ranking_label == HIGH_OPPORTUNITY
            ),
            "note": "Latest stored opportunity_assessments only. These are not as-of-T G3 labels.",
        },
        "g3": g3,
        "collection_health": health,
        "collection_continuity": continuity,
        "preserved_records": {
            "historical_evaluations": [
                {"id": row.id, "horizon": row.horizon, "outcomes_measured": row.outcomes_measured}
                for row in historical_evals
            ],
            "quality_historical_evaluations": [
                {"id": row.id, "horizon": row.horizon, "outcomes_measured": row.outcomes_measured}
                for row in quality_evals
            ],
            "note": "Listed for comparison only. This report does not rewrite those rows.",
        },
        "repeat_phase6_when": {
            "min_collection_days": 14,
            "min_tokens_with_7_days": 100,
            "min_holdout_days_after_purge": 7,
            "g3_measured_holdout_min": 30,
            "note": (
                "Repeat Phase 6 after ~14 days of continuous 15-minute collection, "
                "with a 48h research / 90-minute purge / remaining holdout, and only if "
                "as-of-T SCORED+HIGH_OPPORTUNITY (G3) can populate without lowering floors."
            ),
        },
    }


def build_collection_continuity_report(
    session: Session,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    """Scan-gap continuity plus bounded snapshot calendar stats. No full snapshot ORM load."""

    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    discovery_scans = list(
        session.scalars(select(DiscoveryScan).order_by(DiscoveryScan.started_at.desc(), DiscoveryScan.id.desc())).all()
    )
    first_at, last_at = session.execute(
        select(func.min(MarketSnapshot.recorded_at), func.max(MarketSnapshot.recorded_at))
    ).one()
    first_at = _stamp(first_at)
    last_at = _stamp(last_at)
    day_rows = session.execute(
        select(func.date(MarketSnapshot.recorded_at), func.count(MarketSnapshot.id)).group_by(
            func.date(MarketSnapshot.recorded_at)
        )
    ).all()
    continuity = collection_continuity(
        discovery_scans,
        [],
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
    )
    continuity["calendar_span_days"] = history_span_days(first_at, last_at)
    continuity["earliest_snapshot_at"] = first_at.isoformat() if first_at else None
    continuity["latest_snapshot_at"] = last_at.isoformat() if last_at else None
    if last_at is not None:
        continuity["latest_snapshot_age_minutes"] = round(max((now - last_at).total_seconds() / 60.0, 0.0), 6)
    continuity["snapshots_per_utc_day"] = [
        {"date": str(day or "unknown"), "snapshots": int(total or 0)}
        for day, total in sorted(day_rows, key=lambda item: str(item[0] or "unknown"))
    ]
    return continuity


def build_collection_health_report(
    session: Session,
    settings: Settings | None = None,
    scheduler: DiscoveryScheduler | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    """Read-only collection health. Does not scan, back up, or write the catalog."""

    settings = settings or get_settings()
    scheduler = scheduler or get_scheduler()
    now = as_utc(now) or utc_now()
    from app.data_protection import database_identity
    from app.services.sqlite_backup import last_successful_backup, latest_backup_status

    last_at = _stamp(session.scalar(select(func.max(MarketSnapshot.recorded_at))))
    snapshot_count = int(session.scalar(select(func.count(MarketSnapshot.id))) or 0)
    tokens_with_history = int(
        session.scalar(select(func.count(func.distinct(MarketSnapshot.token_id)))) or 0
    )
    discovery_scans = list(
        session.scalars(select(DiscoveryScan).order_by(DiscoveryScan.started_at.desc(), DiscoveryScan.id.desc())).all()
    )
    continuity = collection_continuity(
        discovery_scans,
        [],
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
    )
    return collection_health(
        discovery_scans,
        last_snapshot_at=last_at,
        scheduler=scheduler,
        expected_interval_minutes=settings.auto_discovery_interval_minutes,
        now=now,
        snapshot_count=snapshot_count,
        tokens_with_history=tokens_with_history,
        database_identity=database_identity(settings.database_url),
        last_successful_backup=last_successful_backup(session),
        last_backup=latest_backup_status(session),
        collection_gaps={
            "longest_gap_between_completed_scans_minutes": continuity.get(
                "longest_gap_between_completed_scans_minutes"
            ),
            "longest_gap": continuity.get("longest_gap"),
            "median_gap_between_completed_scans_minutes": continuity.get(
                "median_gap_between_completed_scans_minutes"
            ),
            "failed_scans_total": continuity.get("failed_scans_total"),
            "interrupted_scans_total": continuity.get("interrupted_scans_total"),
        },
    )


def collection_health(
    discovery_scans: list[DiscoveryScan],
    *,
    last_snapshot_at: datetime | None,
    scheduler: DiscoveryScheduler,
    expected_interval_minutes: float,
    now: datetime,
    snapshot_count: int = 0,
    tokens_with_history: int = 0,
    database_identity: dict | None = None,
    last_successful_backup: dict | None = None,
    last_backup: dict | None = None,
    collection_gaps: dict | None = None,
) -> dict:
    ordered = sorted(discovery_scans, key=lambda item: as_utc(item.started_at) or now, reverse=True)
    last_success = next((item for item in ordered if item.status == COMPLETED), None)
    last_fail = next((item for item in ordered if item.status in FAILURE_STATUSES), None)
    consec = consecutive_failures([item.status for item in ordered])
    last_success_at = as_utc(last_success.finished_at or last_success.started_at) if last_success else None
    last_fail_at = as_utc(last_fail.finished_at or last_fail.started_at) if last_fail else None
    snapshot_age_minutes = None
    if last_snapshot_at is not None:
        snapshot_age_minutes = round(max((now - last_snapshot_at).total_seconds() / 60.0, 0), 6)
    expected = expected_interval_minutes
    recent = snapshot_age_minutes is not None and snapshot_age_minutes <= expected * 2
    actual_since_success = None
    if last_success_at is not None:
        actual_since_success = round(max((now - last_success_at).total_seconds() / 60.0, 0), 6)
    healthy = bool(
        scheduler.enabled
        and scheduler.running
        and recent
        and consec == 0
        and last_success is not None
    )
    reasons: list[str] = []
    if not scheduler.enabled:
        reasons.append("scheduler_disabled")
    if not scheduler.running:
        reasons.append("scheduler_not_running")
    if not recent:
        reasons.append("snapshots_not_recent")
    if consec:
        reasons.append("consecutive_discovery_failures")
    if last_success is None:
        reasons.append("no_completed_discovery_scan")
    return {
        "scheduler_enabled": scheduler.enabled,
        "scheduler_running": scheduler.running,
        "scan_in_progress": scheduler.is_busy(),
        "expected_interval_minutes": expected,
        "last_successful_discovery_scan_id": last_success.id if last_success else None,
        "last_successful_discovery_at": last_success_at.isoformat() if last_success_at else None,
        "last_failed_discovery_scan_id": last_fail.id if last_fail else None,
        "last_failed_discovery_at": last_fail_at.isoformat() if last_fail_at else None,
        "consecutive_scan_failures": consec,
        "minutes_since_last_completed_scan": actual_since_success,
        "latest_snapshot_at": last_snapshot_at.isoformat() if last_snapshot_at else None,
        "minutes_since_latest_snapshot": snapshot_age_minutes,
        "recent_snapshots": recent,
        "snapshot_count": snapshot_count,
        "tokens_with_history": tokens_with_history,
        "collection_gaps": collection_gaps or {},
        "database_identity": database_identity or {},
        "last_successful_backup": last_successful_backup,
        "last_backup": last_backup,
        "collection_healthy": healthy,
        "unhealthy_reasons": reasons,
        "note": (
            "Enabled is not healthy. Healthy requires the in-process scheduler running, "
            "a completed discovery scan, zero consecutive failures, and a snapshot no older "
            "than twice the expected interval. Scan totals come from discovery_scans. "
            "Process uptime is not stored. Backup failures are reported and never auto-restored."
        ),
    }
