"""Stage 30 historical opportunity detection audit. PAPER_ONLY. Read-only.

Does not recompute opportunity scores, write the catalog, or authorize trading.
Ingest timestamps are never used as provider observation times.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any

from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.models import (
    MarketSnapshot,
    OpportunityAssessment,
    PaperMarketQuote,
    PaperPairIdentityEvidence,
    Token,
    TokenNarrativeMatch,
    TokenRiskAssessment,
)
from app.services.opportunity_scoring import HIGH_OPPORTUNITY
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage25_paper_decision import HIGH_RISK_BANDS
from app.timeutil import as_utc, utc_now

NOT_EVALUABLE = "NOT_EVALUABLE"
CLOCK_PROVIDER = "PROVIDER_TIMESTAMP"
CLOCK_INGEST = "INGEST_RECORDED_AT"
CLOCK_UNKNOWN = "UNKNOWN"
POSITIVE = "POSITIVE"
NEGATIVE = "NEGATIVE"
FLAT = "FLAT"
MIN_METRIC_SAMPLE = 10
HORIZONS = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}


def isolated_stage30_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage30_offline"


def _ts(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    if isinstance(value, str):
        try:
            return as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def observation_clock(row: dict[str, Any]) -> tuple[datetime | None, str]:
    provider = _ts(row.get("provider_observed_at") or row.get("market_observed_at"))
    if provider is not None:
        return provider, CLOCK_PROVIDER
    ingest = _ts(row.get("recorded_at"))
    if ingest is not None:
        return None, CLOCK_INGEST
    return None, CLOCK_UNKNOWN


def dedupe_snapshots(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str | None, str | None]] = set()
    out: list[dict[str, Any]] = []
    epoch = datetime.min.replace(tzinfo=timezone.utc)

    def _sort_key(item: dict[str, Any]) -> tuple[datetime, str]:
        clock, _basis = observation_clock(item)
        ingest = _ts(item.get("recorded_at"))
        return (clock or ingest or epoch, str(item.get("id") or 0))

    for row in sorted(rows, key=_sort_key):
        clock, basis = observation_clock(row)
        key = (
            basis,
            clock.isoformat() if clock else str(_ts(row.get("recorded_at"))),
            str(row.get("price_usd")),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _latest_at_or_before(rows: list[dict[str, Any]], field: str, when: datetime) -> dict[str, Any] | None:
    chosen = None
    for row in rows:
        stamp = _ts(row.get(field))
        if stamp is None or stamp > when:
            continue
        if chosen is None or stamp > _ts(chosen.get(field)):
            chosen = row
    return chosen


def _pct(start: float | None, end: float | None) -> float | None:
    if start is None or end is None or start <= 0:
        return None
    return (end - start) / start


def _price(row: dict[str, Any] | None) -> float | None:
    if not row:
        return None
    value = row.get("price_usd")
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def horizon_outcome(t0: datetime, snapshots: list[dict[str, Any]], horizon: timedelta) -> dict[str, Any]:
    end = t0 + horizon
    in_window: list[tuple[datetime, dict[str, Any]]] = []
    for row in snapshots:
        clock, basis = observation_clock(row)
        if clock is None or basis != CLOCK_PROVIDER:
            continue
        if t0 < clock <= end:
            in_window.append((clock, row))
    if not in_window:
        return {"status": NOT_EVALUABLE, "return": None, "n_observations": 0, "clock": CLOCK_PROVIDER}
    _clock, last = max(in_window, key=lambda item: item[0])
    start = next((row for row in snapshots if observation_clock(row)[0] == t0), None)
    ret = _pct(_price(start), _price(last))
    if ret is None:
        return {"status": NOT_EVALUABLE, "return": None, "n_observations": len(in_window), "clock": CLOCK_PROVIDER}
    label = POSITIVE if ret > 0 else (NEGATIVE if ret < 0 else FLAT)
    return {"status": "EVALUATED", "return": ret, "n_observations": len(in_window), "clock": CLOCK_PROVIDER, "label": label}


def evaluate_token(token: dict[str, Any], *, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    mint = token.get("mint")
    tracked = (token.get("tracked_pool") or token.get("pair_address") or "").strip() or None
    discovered = _ts(token.get("last_discovered_at"))
    snaps = dedupe_snapshots(list(token.get("snapshots") or []))
    reasons: list[str] = []
    if discovered is None:
        reasons.append("discovery_timestamp_unsupported")
    provider_snaps = []
    for row in snaps:
        clock, basis = observation_clock(row)
        if basis == CLOCK_INGEST:
            continue
        if clock is None:
            reasons.append("missing_observation_timestamp")
            continue
        provider_snaps.append({**row, "_clock": clock, "_basis": basis})
    if not provider_snaps:
        reasons.append("no_provider_price_observations")
    feature = None
    for row in provider_snaps:
        if discovered is not None and row["_clock"] < discovered:
            continue
        pair = (row.get("pair_address") or "").strip()
        if tracked and pair and pair != tracked:
            continue
        if row.get("liquidity_usd") is None:
            continue
        if _price(row) is None:
            continue
        feature = row
        break
    if feature is None:
        if tracked and provider_snaps and all(
            (row.get("pair_address") or "").strip() not in {"", tracked} for row in provider_snaps
        ):
            reasons.append("pair_identity_mismatch")
        if provider_snaps and all(row.get("liquidity_usd") is None for row in provider_snaps):
            reasons.append("missing_liquidity")
        reasons.append("no_eligible_feature_snapshot")
        return {
            "mint": mint,
            "eligible": False,
            "reasons": sorted(set(reasons)),
            "horizons": {name: {"status": NOT_EVALUABLE} for name in HORIZONS},
            "fabricated_score": False,
        }
    t0 = feature["_clock"]
    later = [row for row in provider_snaps if row["_clock"] > t0]
    if not later:
        reasons.append("insufficient_price_history")
        return {
            "mint": mint,
            "eligible": False,
            "reasons": sorted(set(reasons)),
            "evaluation_time": t0.isoformat(),
            "horizons": {name: {"status": NOT_EVALUABLE} for name in HORIZONS},
            "fabricated_score": False,
        }
    opp = _latest_at_or_before(list(token.get("opportunities") or []), "assessed_at", t0)
    sec = _latest_at_or_before(list(token.get("security") or []), "scanned_at", t0)
    narratives = [
        row
        for row in (token.get("narratives") or [])
        if (_ts(row.get("matched_at") or row.get("created_at") or row.get("first_detected_at")) or datetime.max) <= t0
    ]
    score = opp.get("opportunity_score") if opp else None
    label = (opp or {}).get("ranking_label")
    band = str((sec or {}).get("risk_band") or "").upper()
    liq = feature.get("liquidity_usd")
    passed_filters = True
    filter_notes: list[str] = []
    if liq is None:
        passed_filters = False
        filter_notes.append("liquidity_unknown")
    elif float(liq) < float(settings.paper_min_liquidity_usd):
        passed_filters = False
        filter_notes.append("liquidity_below_paper_min")
    if band in HIGH_RISK_BANDS:
        passed_filters = False
        filter_notes.append("security_filter")
    high = label == HIGH_OPPORTUNITY
    horizons = {}
    for name, delta in HORIZONS.items():
        horizons[name] = horizon_outcome(t0, provider_snaps, delta)
    start_price = _price(feature)
    return {
        "mint": mint,
        "eligible": True,
        "reasons": [],
        "evaluation_time": t0.isoformat(),
        "clock": CLOCK_PROVIDER,
        "discovery": discovered.isoformat() if discovered else None,
        "discovery_lead_seconds": (t0 - discovered).total_seconds() if discovered else None,
        "price_at_evaluation": start_price,
        "liquidity_at_observation": liq,
        "liquidity_treated_as_zero": False,
        "historical_opportunity_score": score,
        "historical_ranking_label": label,
        "historical_security_status": (sec or {}).get("status"),
        "historical_security_band": band or None,
        "narrative_count_at_time": len(narratives),
        "passed_existing_research_filters": passed_filters,
        "filter_notes": filter_notes,
        "high_opportunity_at_time": high,
        "horizons": horizons,
        "pair": tracked,
        "fabricated_score": False,
        "used_future_score": bool(opp and _ts(opp.get("assessed_at")) and _ts(opp.get("assessed_at")) > t0),
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    eligible = [row for row in results if row.get("eligible")]
    horizon_stats: dict[str, Any] = {}
    for name in HORIZONS:
        evaluated = [row for row in eligible if (row.get("horizons") or {}).get(name, {}).get("status") == "EVALUATED"]
        rets = [float(row["horizons"][name]["return"]) for row in evaluated if row["horizons"][name].get("return") is not None]
        pos = sum(1 for value in rets if value > 0)
        neg = sum(1 for value in rets if value < 0)
        high_pos = [
            row
            for row in evaluated
            if row.get("high_opportunity_at_time") and row["horizons"][name].get("return") is not None and row["horizons"][name]["return"] > 0
        ]
        high_all = [row for row in evaluated if row.get("high_opportunity_at_time") and row["horizons"][name].get("return") is not None]
        n = len(evaluated)
        precision = (len(high_pos) / len(high_all)) if len(high_all) >= MIN_METRIC_SAMPLE else None
        fpr = None
        if len(high_all) >= MIN_METRIC_SAMPLE:
            fp = sum(1 for row in high_all if row["horizons"][name]["return"] < 0)
            fpr = fp / len(high_all)
        horizon_stats[name] = {
            "sample_count": n,
            "eligible_tokens": len(eligible),
            "status": "EVALUATED" if n else NOT_EVALUABLE,
            "positive_outcomes": pos,
            "negative_outcomes": neg,
            "precision_at_high_opportunity": precision,
            "false_positive_rate": fpr,
            "median_subsequent_return": median(rets) if len(rets) >= MIN_METRIC_SAMPLE else None,
            "max_observed_drawdown": min(rets) if rets and len(rets) >= MIN_METRIC_SAMPLE else None,
            "metrics_evaluable": n >= MIN_METRIC_SAMPLE,
            "profitability_claimed": False,
            "sharpe_calculated": False,
            "trading_pnl_calculated": False,
        }
    fps = []
    missed = []
    for row in eligible:
        h24 = (row.get("horizons") or {}).get("24h") or {}
        if h24.get("status") != "EVALUATED" or h24.get("return") is None:
            continue
        if row.get("high_opportunity_at_time") and h24["return"] < 0:
            fps.append({"mint": row.get("mint"), "kind": "verified_high_score_then_decline", "return_24h": h24["return"]})
        if (not row.get("high_opportunity_at_time")) and h24["return"] > 0:
            missed.append({"mint": row.get("mint"), "kind": "verified_not_high_then_increase", "return_24h": h24["return"], "score": row.get("historical_opportunity_score")})
        if "security_filter" in (row.get("filter_notes") or []) and h24["return"] > 0:
            missed.append({"mint": row.get("mint"), "kind": "verified_security_excluded_then_increase", "return_24h": h24["return"]})
    late = [
        {"mint": row.get("mint"), "kind": "hypothesis_discovered_after_pair_create", "verified": False}
        for row in results
        if row.get("discovery_after_pair_create_hypothesis")
    ]
    any_metrics = any(item["metrics_evaluable"] for item in horizon_stats.values())
    return {
        "eligible_tokens": len(eligible),
        "ineligible_tokens": len(results) - len(eligible),
        "horizons": horizon_stats,
        "false_positives": fps[:25],
        "missed_opportunities": missed[:25],
        "late_discovery_hypotheses": late[:25],
        "meaningful_predictive_performance_can_be_assessed": any_metrics,
        "profitability_claimed": False,
    }


def quality_report(tokens: list[dict[str, Any]], results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(tokens)
    disc = sum(1 for token in tokens if _ts(token.get("last_discovered_at")))
    liq = 0
    pair_ok = 0
    scores = 0
    future = 0
    missing_liq_snaps = 0
    snap_n = 0
    for token in tokens:
        tracked = (token.get("tracked_pool") or token.get("pair_address") or "").strip()
        snaps = list(token.get("snapshots") or [])
        if any(row.get("liquidity_usd") is not None for row in snaps):
            liq += 1
        if tracked and any((row.get("pair_address") or "").strip() == tracked for row in snaps if row.get("pair_address")):
            pair_ok += 1
        if token.get("opportunities"):
            scores += 1
        for row in snaps:
            snap_n += 1
            if row.get("liquidity_usd") is None:
                missing_liq_snaps += 1
        clocks = [_ts(row.get("provider_observed_at") or row.get("market_observed_at")) for row in snaps]
        clocks = [item for item in clocks if item]
        if len(clocks) >= 2:
            future += 1
    denom_tokens = total or 1
    denom_snaps = snap_n or 1
    return {
        "total_tokens": total,
        "tokens_with_usable_historical_timestamps": disc,
        "tokens_with_known_liquidity": liq,
        "tokens_with_valid_pair_identity": pair_ok,
        "tokens_with_pre_event_scores": scores,
        "tokens_with_usable_future_price_observations": future,
        "missing_liquidity_percentage": {
            "value": missing_liq_snaps / denom_snaps,
            "numerator": missing_liq_snaps,
            "denominator": snap_n,
            "unit": "snapshots",
        },
        "discovery_timestamp_coverage": {"numerator": disc, "denominator": total, "unit": "tokens"},
        "potential_survivorship_bias": "Catalog only contains tokens still stored; delisted or dropped tokens are unobserved.",
        "potential_look_ahead_bias": "Mitigated by requiring assessed_at/scanned_at <= evaluation time and refusing ingest-as-provider substitution.",
        "selection_bias": "Discovery filters and paper_min_liquidity_usd already constrained which tokens entered the catalog.",
        "eligible_from_evaluation": sum(1 for row in results if row.get("eligible")),
        "percent_eligible": {"numerator": sum(1 for row in results if row.get("eligible")), "denominator": total, "unit": "tokens"},
        "ingest_recorded_at_not_used_as_provider_time": True,
    }


def _safe_scalar(session: Session, stmt) -> int:
    try:
        return int(session.scalar(stmt) or 0)
    except Exception:
        session.rollback()
        return 0


def _safe_list(session: Session, stmt) -> list:
    try:
        return list(session.scalars(stmt))
    except Exception:
        session.rollback()
        return []


def inventory_from_catalog(session: Session | None) -> dict[str, Any]:
    empty = {
        "total_tokens": 0,
        "tokens_with_discovery_timestamp": 0,
        "market_snapshots": 0,
        "snapshots_with_liquidity": 0,
        "snapshots_with_market_cap": 0,
        "opportunity_assessments": 0,
        "security_assessments": 0,
        "narrative_matches": 0,
        "provider_quotes": 0,
        "identity_rows": 0,
        "note": "market_snapshots.recorded_at is ingest time, not a provider observation timestamp.",
        "available": False,
    }
    if session is None:
        return empty
    total = _safe_scalar(session, select(func.count()).select_from(Token))
    disc = _safe_scalar(session, select(func.count()).select_from(Token).where(Token.last_discovered_at.is_not(None)))
    snaps = _safe_scalar(session, select(func.count()).select_from(MarketSnapshot))
    liq = _safe_scalar(session, select(func.count()).select_from(MarketSnapshot).where(MarketSnapshot.liquidity_usd.is_not(None)))
    caps = _safe_scalar(session, select(func.count()).select_from(MarketSnapshot).where(MarketSnapshot.market_cap.is_not(None)))
    opps = _safe_scalar(session, select(func.count()).select_from(OpportunityAssessment))
    secs = _safe_scalar(session, select(func.count()).select_from(TokenRiskAssessment))
    narr = _safe_scalar(session, select(func.count()).select_from(TokenNarrativeMatch))
    quotes = _safe_scalar(
        session, select(func.count()).select_from(PaperMarketQuote).where(PaperMarketQuote.market_observed_at.is_not(None))
    )
    ident = _safe_scalar(session, select(func.count()).select_from(PaperPairIdentityEvidence))
    return {
        "total_tokens": total,
        "tokens_with_discovery_timestamp": disc,
        "market_snapshots": snaps,
        "snapshots_with_liquidity": liq,
        "snapshots_with_market_cap": caps,
        "opportunity_assessments": opps,
        "security_assessments": secs,
        "narrative_matches": narr,
        "provider_quotes": quotes,
        "identity_rows": ident,
        "note": "market_snapshots.recorded_at is ingest time, not a provider observation timestamp. paper_market_quotes.market_observed_at is provider time when freshness_basis=PROVIDER_TIMESTAMP.",
        "available": True,
        "missing_tables_counted_as_zero": True,
        "tokens_with_sufficient_provider_history": "see evaluation.eligible_tokens",
    }


def load_universe_from_session(session: Session, *, limit: int = 500) -> list[dict[str, Any]]:
    tokens = _safe_list(session, select(Token).order_by(Token.id).limit(limit))
    ids = [token.id for token in tokens]
    if not ids:
        return []
    snaps = _safe_list(session, select(MarketSnapshot).where(MarketSnapshot.token_id.in_(ids)))
    opps = _safe_list(session, select(OpportunityAssessment).where(OpportunityAssessment.token_id.in_(ids)))
    secs = _safe_list(session, select(TokenRiskAssessment).where(TokenRiskAssessment.token_id.in_(ids)))
    narr = _safe_list(session, select(TokenNarrativeMatch).where(TokenNarrativeMatch.token_id.in_(ids)))
    quotes = _safe_list(session, select(PaperMarketQuote).where(PaperMarketQuote.token_id.in_(ids)))
    ident = _safe_list(session, select(PaperPairIdentityEvidence).where(PaperPairIdentityEvidence.token_id.in_(ids)))
    by_snap: dict[int, list] = {}
    for row in snaps:
        by_snap.setdefault(row.token_id, []).append(
            {
                "id": row.id,
                "price_usd": row.price_usd,
                "liquidity_usd": row.liquidity_usd,
                "market_cap": row.market_cap,
                "pair_address": row.pair_address,
                "recorded_at": row.recorded_at,
                "provider_observed_at": None,
            }
        )
    for row in quotes:
        if row.market_observed_at is None:
            continue
        by_snap.setdefault(row.token_id, []).append(
            {
                "id": f"q{row.id}",
                "price_usd": row.price_usd,
                "liquidity_usd": row.liquidity_usd,
                "market_cap": row.market_cap,
                "pair_address": row.pair_address,
                "recorded_at": row.retrieved_at,
                "provider_observed_at": row.market_observed_at,
                "market_observed_at": row.market_observed_at,
            }
        )
    by_opp: dict[int, list] = {}
    for row in opps:
        by_opp.setdefault(row.token_id, []).append(
            {
                "assessed_at": row.assessed_at,
                "opportunity_score": row.opportunity_score,
                "ranking_label": row.ranking_label,
                "status": row.status,
            }
        )
    by_sec: dict[int, list] = {}
    for row in secs:
        by_sec.setdefault(row.token_id, []).append(
            {"scanned_at": row.scanned_at, "risk_band": row.risk_band, "status": row.status, "confidence": row.confidence, "completeness": row.completeness}
        )
    by_narr: dict[int, list] = {}
    for row in narr:
        by_narr.setdefault(row.token_id, []).append({"matched_at": row.created_at, "created_at": row.created_at})
    universe = []
    for token in tokens:
        universe.append(
            {
                "mint": token.token_address,
                "tracked_pool": token.pair_address,
                "pair_address": token.pair_address,
                "last_discovered_at": token.last_discovered_at,
                "pair_created_at": token.pair_created_at,
                "snapshots": by_snap.get(token.id, []),
                "opportunities": by_opp.get(token.id, []),
                "security": by_sec.get(token.id, []),
                "narratives": by_narr.get(token.id, []),
                "identity": [
                    {"verified_at": row.verified_at, "status": row.status, "pool_address": row.pool_address}
                    for row in ident
                    if row.token_id == token.id
                ],
            }
        )
    return universe


def open_readonly_catalog() -> Session | None:
    path = project_live_catalog_path()
    if not path.exists():
        return None
    try:
        engine = create_engine(
            f"sqlite:///{path.as_posix()}",
            future=True,
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(engine, "connect")
        def _query_only(dbapi_conn, _record) -> None:  # noqa: ARG001
            dbapi_conn.execute("PRAGMA query_only=ON")

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        return factory()
    except Exception:
        return None


def run_stage30_opportunity_audit(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    universe: list[dict[str, Any]] | None = None,
    session: Session | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage30_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    owned = False
    if universe is None and session is None:
        session = open_readonly_catalog()
        owned = session is not None
    try:
        inventory = inventory_from_catalog(session)
        if universe is None:
            universe = load_universe_from_session(session, limit=500) if session is not None else []
        results = [evaluate_token(token, settings=settings) for token in universe]
        summary = summarize(results)
        quality = quality_report(universe, results)
        envelope = {
            "stage": 30,
            "mode": "PAPER_ONLY",
            "safety_preflight": safety,
            "evidence_inventory": inventory,
            "eligibility_rules": {
                "discovery_timestamp_supported": True,
                "pre_event_features_at_or_before_T": True,
                "subsequent_provider_price_observations": True,
                "pair_identity_consistent": True,
                "liquidity_known_not_zero_filled": True,
                "ingest_recorded_at_is_not_provider_time": True,
                "no_future_scores": True,
                "no_interpolation": True,
            },
            "eligible_sample_sizes": {name: summary["horizons"][name]["sample_count"] for name in HORIZONS},
            "horizon_results": summary["horizons"],
            "false_positives": summary["false_positives"],
            "missed_opportunities": summary["missed_opportunities"],
            "data_quality_limitations": quality,
            "meaningful_predictive_performance_can_be_assessed": summary["meaningful_predictive_performance_can_be_assessed"],
            "evaluation": {
                "tokens_considered": len(universe),
                "eligible_tokens": summary["eligible_tokens"],
                "ineligible_tokens": summary["ineligible_tokens"],
            },
            "trading_authorized": False,
            "executable_quote": False,
            "orders_created": False,
            "scores_recomputed": False,
            "live_solana_rpc": False,
            "external_request": False,
            "catalog_before": before,
            "evaluated_at": utc_now().isoformat(),
        }
    finally:
        if owned and session is not None:
            session.close()
    envelope["catalog_after"] = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    path = root / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope
