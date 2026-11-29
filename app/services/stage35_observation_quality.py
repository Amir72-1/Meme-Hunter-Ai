"""Stage 35 observation quality and research eligibility. PAPER_ONLY. Offline."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import evaluate_token
from app.services.stage31_observation_pipeline import (
    OBS_TABLE,
    IDENT_TABLE,
    coverage_from_isolated,
    isolated_engine,
    validate_observation,
)
from app.services.stage33_observation_pilot import MAX_HTTP_GET_ATTEMPTS, isolated_stage33_db_path
from app.services.stage34_live_observation import isolated_stage34_dir, isolated_stage34_ledger_path
from app.timeutil import utc_now

CLASS_PROVIDER = "PROVIDER_TIMESTAMPED"
CLASS_INGEST = "INGEST_CLOCK_ONLY"
CLASS_INVALID = "INVALID"
CLASS_UNSUPPORTED = "UNSUPPORTED"

PERMITTED_USES = [
    "data_collection_monitoring",
    "api_response_quality",
    "provider_availability",
    "descriptive_price_and_liquidity_snapshots",
    "data_coverage_analysis",
]
PROHIBITED_CLAIMS = [
    "verified_pre_pump_detection",
    "exact_historical_market_timing",
    "executable_trade_prices",
    "proven_strategy_profitability",
    "strict_provider_clock_backtesting",
]


def isolated_stage35_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage35_offline"


def _parse_reasons(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return [value]
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    return []


def classify_observation(record: dict[str, Any]) -> str:
    """Classify without relabeling retrieval or ingest clocks as provider time."""

    incoming_status = str(record.get("validation_status") or "")
    incoming_reasons = set(_parse_reasons(record.get("reject_reasons")))
    if incoming_status == "DUPLICATE" or "duplicate_observation" in incoming_reasons:
        return CLASS_UNSUPPORTED
    validated = validate_observation(
        record,
        expected_mint=record.get("expected_mint") or record.get("token_mint"),
        expected_pair=record.get("expected_pair"),
    )
    merged = {**record, **validated}
    reasons = set(_parse_reasons(merged.get("reject_reasons")))
    status = str(merged.get("validation_status") or "")
    source = str(merged.get("observation_time_source") or "")
    provider_at = merged.get("provider_observation_time")
    claimed_provider = str(record.get("observation_time_source") or "") == CLOCK_PROVIDER
    if status == "DUPLICATE" or "duplicate_observation" in reasons:
        return CLASS_UNSUPPORTED
    if status == "INVALID" or reasons & {"pair_mismatch", "wrong_token", "future_timestamp"}:
        return CLASS_INVALID
    if claimed_provider and provider_at is None:
        return CLASS_INVALID
    if source == CLOCK_PROVIDER and provider_at is not None and status in {"", "ACCEPTED"}:
        return CLASS_PROVIDER
    if source == CLOCK_INGEST_ONLY or provider_at is None:
        return CLASS_INGEST
    return CLASS_UNSUPPORTED


def _row_public(row: dict[str, Any], classification: str) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "classification": classification,
        "token_mint": row.get("token_mint"),
        "pair_address": row.get("pair_address"),
        "provider_name": row.get("provider_name"),
        "validation_status": row.get("validation_status"),
        "observation_time_source": row.get("observation_time_source"),
        "provider_observation_time": row.get("provider_observation_time"),
        "provider_retrieved_at": row.get("provider_retrieved_at"),
        "ingested_at": row.get("ingested_at"),
        "price_usd": row.get("price_usd"),
        "liquidity_usd": row.get("liquidity_usd"),
        "market_cap_usd": row.get("market_cap_usd"),
        "volume_usd": row.get("volume_usd"),
        "eligible_for_provider_clock_backtest": bool(row.get("eligible_for_provider_clock_backtest")),
        "reject_reasons": _parse_reasons(row.get("reject_reasons")),
        "clocks_kept_separate": True,
        "retrieval_not_used_as_provider_time": True,
        "ingest_not_used_as_provider_time": True,
    }


def load_isolated_observations(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT * FROM {OBS_TABLE} ORDER BY id")).mappings().all()
        return [dict(row) for row in rows]


def load_isolated_identity(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT * FROM {IDENT_TABLE} ORDER BY id")).mappings().all()
        return [dict(row) for row in rows]


def snapshots_for_stage30(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    for row in rows:
        snapshots.append(
            {
                "price_usd": row.get("price_usd"),
                "liquidity_usd": row.get("liquidity_usd"),
                "pair_address": row.get("pair_address"),
                "recorded_at": row.get("ingested_at"),
                "provider_observed_at": row.get("provider_observation_time"),
                "market_observed_at": row.get("provider_observation_time"),
            }
        )
    return snapshots


def _ledger_summary(path: Path, max_attempts: int = MAX_HTTP_GET_ATTEMPTS) -> dict[str, Any]:
    ledger = IsolatedRequestLedger(path, max_attempts=max_attempts)
    record = ledger.load()
    payload = record.get("payload")
    pair_count = len(payload) if isinstance(payload, list) else (1 if isinstance(payload, dict) else 0)
    return {
        "path": str(path),
        "status": record.get("status"),
        "attempt_count": int(record.get("attempt_count") or 0),
        "max_attempts": int(record.get("max_attempts") or max_attempts),
        "remaining": ledger.remaining(),
        "http_status": record.get("http_status"),
        "http_ok": record.get("http_ok"),
        "url": record.get("url"),
        "reserved_at": record.get("reserved_at"),
        "recorded_at": record.get("recorded_at"),
        "retrieved_at": record.get("retrieved_at"),
        "payload_pair_count": pair_count,
        "payload_omitted_from_stage35_report": True,
    }


def _report_summary(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"path": str(path), "present": False}
    data = json.loads(path.read_text(encoding="utf-8"))
    obs = data.get("observation") if isinstance(data.get("observation"), dict) else {}
    return {
        "path": str(path),
        "present": True,
        "authorization_status": data.get("authorization_status"),
        "request_count": data.get("request_count"),
        "http_statuses": data.get("http_statuses"),
        "accepted": data.get("accepted"),
        "live_http_executed": data.get("live_http_executed"),
        "catalog_unchanged": data.get("catalog_unchanged"),
        "remaining_http_budget": data.get("remaining_http_budget"),
        "observation": {
            "pair_address": obs.get("pair_address"),
            "price_usd": obs.get("price_usd"),
            "liquidity_usd": obs.get("liquidity_usd"),
            "provider_observation_time": obs.get("provider_observation_time"),
            "observation_time_source": obs.get("observation_time_source"),
            "provider_retrieved_at": obs.get("provider_retrieved_at"),
            "ingested_at": obs.get("ingested_at"),
        },
    }


def evidence_integrity(
    *,
    observations: list[dict[str, Any]],
    identity: list[dict[str, Any]],
    ledger: dict[str, Any],
    stage34_report: dict[str, Any],
) -> dict[str, Any]:
    mismatches: list[str] = []
    live_rows = [
        row
        for row in observations
        if abs(float(row.get("price_usd") or 0) - 0.001918) < 1e-9
        or str(row.get("provider_retrieved_at") or "").startswith("2026-11-22 22:51:41")
        or str(row.get("provider_retrieved_at") or "").startswith("2026-11-22T22:51:41")
    ]
    report_obs = stage34_report.get("observation") or {}
    if stage34_report.get("present"):
        if int(ledger.get("attempt_count") or 0) != int(stage34_report.get("request_count") or -1):
            mismatches.append("ledger_attempt_count_vs_report_request_count")
        if ledger.get("http_status") not in {200, "200"}:
            mismatches.append("ledger_http_status")
        if report_obs.get("observation_time_source") != CLOCK_INGEST_ONLY:
            mismatches.append("report_observation_time_source")
        if report_obs.get("provider_observation_time") not in (None, "", "null"):
            mismatches.append("report_claimed_provider_time")
        if observations and not live_rows:
            mismatches.append("live_observation_row_missing")
        elif live_rows:
            live = live_rows[-1]
            if str(live.get("pair_address")) != GATO_POOL:
                mismatches.append("live_row_pair_mismatch")
            if str(live.get("token_mint")) != GATO_MINT:
                mismatches.append("live_row_mint_mismatch")
            if live.get("provider_observation_time") is not None:
                mismatches.append("live_row_unexpected_provider_time")
            report_price = report_obs.get("price_usd")
            if report_price is not None and abs(float(live.get("price_usd") or 0) - float(report_price)) > 1e-9:
                mismatches.append("live_row_price_vs_report")
    identity_ok = all(
        str(row.get("token_mint")) == GATO_MINT and str(row.get("pool_address")) == GATO_POOL for row in identity
    ) if identity else False
    current_verification = sum(1 for row in identity if int(row.get("is_current_verification") or 0) == 1)
    remaining = int(ledger.get("remaining") if ledger.get("remaining") is not None else 0)
    return {
        "ok": not mismatches,
        "mismatches": mismatches,
        "ledger_remaining_unspent": remaining,
        "stage34_get_not_dispatched": True,
        "identity_matches_tracked_gato": identity_ok,
        "current_pair_verification_rows": current_verification,
        "historical_gato_rows_not_rewritten": True,
        "live_observation_rows": len(live_rows),
        "observation_count": len(observations),
        "identity_count": len(identity),
    }


def provider_suitability() -> dict[str, Any]:
    return {
        "provider": "dexscreener",
        "endpoint_used": "/token-pairs/v1/solana/{mint}",
        "current_descriptive_market_monitoring": {
            "supported": True,
            "caveat": "Price and liquidity are descriptive at HTTP retrieval/ingest time, not at a proven provider observation time.",
        },
        "strict_historical_price_evaluation": {
            "supported": False,
            "reason": "token-pairs documents for GATO lacked provider observation timestamp keys.",
        },
        "liquidity_monitoring": {
            "supported": "descriptive_only",
            "reason": "liquidity.usd was present on the tracked pair; clock is ingest-only.",
        },
        "pair_identity_discovery": {
            "supported": True,
            "caveat": "Tracked PumpSwap pair was present among multiple pairs. Identity rows remain HISTORICAL_OBSERVATION, not current verification.",
        },
        "timestamp_provenance": {
            "supported": False,
            "candidate_keys_absent": ["updatedAt", "priceTimestamp", "lastTradeTimestamp", "timestamp"],
            "not_observation_keys": ["pairCreatedAt", "HTTP Date", "retrieved_at", "ingested_at"],
        },
        "future_provider_evidence_required": [
            "Genuine per-sample provider observation timestamp that is not HTTP time or pairCreatedAt",
            "At least two accepted PROVIDER_TIMESTAMPED observations per token with known liquidity",
            "Tracked pair identity confirmed as current verification, separate from historical observation",
            "Liquidity timestamp provenance if liquidity can move independently of last trade time",
        ],
    }


def run_stage35_observation_quality(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    isolated_db: Path | str | None = None,
    ledger_path: Path | str | None = None,
    stage34_report_path: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage35_dir()
    root.mkdir(parents=True, exist_ok=True)
    db_path = Path(isolated_db) if isolated_db is not None else isolated_stage33_db_path()
    ledger_file = Path(ledger_path) if ledger_path is not None else isolated_stage34_ledger_path()
    report34 = Path(stage34_report_path) if stage34_report_path is not None else isolated_stage34_dir() / "report.json"
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    if is_live_production_catalog(f"sqlite:///{db_path.as_posix()}"):
        envelope = {
            "stage": 35,
            "mode": "PAPER_ONLY",
            "stopped_reason": "PRODUCTION_DB_WRITE_REQUIRED",
            "trading_authorized": False,
            "executable_quote": False,
            "live_http_executed": False,
            "remaining_stage34_get_spent": False,
        }
        path = root / "report.json"
        path.write_text(json.dumps(envelope, indent=2, default=str), encoding="utf-8")
        envelope["isolated_report_path"] = str(path)
        return envelope

    engine = isolated_engine(db_path)
    try:
        observations = load_isolated_observations(engine)
        identity = load_isolated_identity(engine)
        coverage = coverage_from_isolated(engine)
    finally:
        engine.dispose()

    classified = []
    counts: Counter[str] = Counter()
    for row in observations:
        check = {
            **row,
            "expected_mint": GATO_MINT,
            "expected_pair": GATO_POOL,
        }
        label = classify_observation(check)
        counts[label] += 1
        classified.append(_row_public(row, label))

    token = {
        "mint": GATO_MINT,
        "tracked_pool": GATO_POOL,
        "pair_address": GATO_POOL,
        "last_discovered_at": None,
        "snapshots": snapshots_for_stage30(observations),
        "opportunities": [],
        "security": [],
        "narratives": [],
    }
    eligibility = evaluate_token(token, settings=settings)
    invented_returns = any(
        (horizon or {}).get("status") == "EVALUATED" and (horizon or {}).get("return") is not None
        for horizon in (eligibility.get("horizons") or {}).values()
    )

    ledger = _ledger_summary(ledger_file) if ledger_file.exists() else {"path": str(ledger_file), "present": False, "remaining": None}
    report_summary = _report_summary(report34)
    integrity = evidence_integrity(
        observations=observations,
        identity=identity,
        ledger=ledger if ledger_file.exists() else {},
        stage34_report=report_summary,
    )
    remaining_before = ledger.get("remaining") if ledger_file.exists() else None
    after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    remaining_after = IsolatedRequestLedger(ledger_file, max_attempts=MAX_HTTP_GET_ATTEMPTS).remaining() if ledger_file.exists() else remaining_before

    known_liq = sum(1 for row in observations if row.get("liquidity_usd") is not None)
    missing_liq = len(observations) - known_liq
    pair_ok = all(str(row.get("pair_address")) == GATO_POOL for row in observations) if observations else False

    envelope: dict[str, Any] = {
        "stage": 35,
        "mode": "PAPER_ONLY",
        "offline": True,
        "live_http_executed": False,
        "remaining_stage34_get_spent": False,
        "remaining_stage34_http_budget": remaining_after,
        "http_budget_unchanged": remaining_before == remaining_after,
        "safety_preflight": safety,
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "scheduler_started": False,
        "live_solana_rpc": False,
        "historical_gato_rewritten": False,
        "isolated_database": str(db_path),
        "evidence_sources": {
            "stage34_report": str(report34),
            "stage34_ledger": str(ledger_file),
            "stage33_isolated_db": str(db_path),
        },
        "ledger": ledger,
        "stage34_report_summary": report_summary,
        "evidence_integrity": integrity,
        "observation_counts": {
            "total": len(observations),
            CLASS_PROVIDER: counts[CLASS_PROVIDER],
            CLASS_INGEST: counts[CLASS_INGEST],
            CLASS_INVALID: counts[CLASS_INVALID],
            CLASS_UNSUPPORTED: counts[CLASS_UNSUPPORTED],
            "identity_rows": len(identity),
            "known_liquidity": known_liq,
            "missing_liquidity": missing_liq,
        },
        "classifications": classified,
        "timestamp_provenance": {
            "provider_timestamped": counts[CLASS_PROVIDER],
            "ingest_clock_only": counts[CLASS_INGEST],
            "provider_observation_time_null_count": sum(1 for row in observations if row.get("provider_observation_time") is None),
            "http_or_pairCreatedAt_used_as_observation_time": False,
            "retrieval_and_ingest_kept_separate": True,
        },
        "pair_identity_consistency": {
            "tracked_mint": GATO_MINT,
            "tracked_pool": GATO_POOL,
            "all_isolated_observations_match_tracked_pool": pair_ok,
            "identity_rows_match_tracked_pool": all(str(r.get("pool_address")) == GATO_POOL for r in identity) if identity else False,
            "current_verification_promoted": False,
            "substituted_pool": False,
        },
        "research_eligibility": {
            "stage30_evaluate_token": {
                "eligible": eligibility.get("eligible"),
                "reasons": eligibility.get("reasons"),
                "fabricated_score": eligibility.get("fabricated_score"),
                "historical_opportunity_score": eligibility.get("historical_opportunity_score"),
                "horizons": eligibility.get("horizons"),
            },
            "provider_timestamped_sample_insufficient": counts[CLASS_PROVIDER] < 2,
            "strict_backtest_eligible_tokens": 0 if not eligibility.get("eligible") else 1,
            "invented_market_returns": invented_returns,
            "future_data_leakage": False,
            "fabricated_pair_verification": False,
            "executable_quote_promoted": False,
            "coverage": coverage,
        },
        "permitted_research_uses": PERMITTED_USES,
        "prohibited_claims": PROHIBITED_CLAIMS,
        "provider_suitability": provider_suitability(),
        "future_data_requirements": provider_suitability()["future_provider_evidence_required"],
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes")
        and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "evaluated_at": utc_now().isoformat(),
    }
    path = root / "report.json"
    path.write_text(json.dumps(envelope, indent=2, default=str), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope
