"""Stage 36 provider-timestamp contract. PAPER_ONLY. Offline. No HTTP."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.market_data_source_plan import provider_endpoint_comparison
from app.services.stage30_opportunity_audit import evaluate_token
from app.services.stage31_observation_pipeline import Stage31MigrationError, validate_observation
from app.services.stage35_observation_quality import (
    CLASS_INGEST,
    CLASS_INVALID,
    CLASS_PROVIDER,
    CLASS_UNSUPPORTED,
    classify_observation,
    snapshots_for_stage30,
)

CONTRACT_RELATIVE = Path("data") / "stage36_offline" / "provider_contract.json"


def isolated_stage36_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage36_offline"


def provider_contract_path() -> Path:
    return isolated_stage36_dir() / "provider_contract.json"


def load_provider_contract() -> dict[str, Any]:
    path = provider_contract_path()
    return json.loads(path.read_text(encoding="utf-8"))


def forbidden_clock_used(record: dict[str, Any]) -> bool:
    provider_at = record.get("provider_observation_time")
    if provider_at is None:
        return False
    retrieved = record.get("provider_retrieved_at")
    ingested = record.get("ingested_at")
    if retrieved is not None and provider_at == retrieved and record.get("observation_time_source") == CLOCK_PROVIDER:
        if record.get("timestamp_backfill_source") in {"retrieved_at", "HTTP Date"}:
            return True
    if ingested is not None and provider_at == ingested and record.get("timestamp_backfill_source") in {
        "ingested_at",
        "recorded_at",
        "pairCreatedAt",
    }:
        return True
    return str(record.get("timestamp_backfill_source") or "") in {
        "recorded_at",
        "pairCreatedAt",
        "pool_created_at",
        "createdAt",
        "HTTP Date",
        "retrieved_at",
        "ingested_at",
    }


def evaluate_against_contract(record: dict[str, Any]) -> dict[str, Any]:
    """Classify one observation against the Stage 36 contract. No I/O."""

    try:
        classification = classify_observation(record)
        validated = validate_observation(
            record,
            expected_mint=record.get("expected_mint") or record.get("token_mint"),
            expected_pair=record.get("expected_pair"),
        )
    except Stage31MigrationError:
        return {
            "classification": CLASS_INVALID,
            "validation_status": "INVALID",
            "reject_reasons": ["forbidden_observation_clock"],
            "liquidity_status": "MISSING" if record.get("liquidity_usd") is None else "KNOWN",
            "clocks_separate": False,
            "eligible_for_provider_clock_backtest": False,
            "provider_observation_time": record.get("provider_observation_time"),
            "provider_retrieved_at": record.get("provider_retrieved_at"),
            "ingested_at": record.get("ingested_at"),
            "observation_time_source": CLOCK_INGEST_ONLY,
        }
    reasons = list(validated.get("reject_reasons") or [])
    if forbidden_clock_used(record):
        classification = CLASS_INVALID
        reasons.append("forbidden_observation_clock")
    liq = record.get("liquidity_usd") if "liquidity_usd" in record else validated.get("liquidity_usd")
    liquidity_status = "KNOWN" if liq is not None else "MISSING"
    if liq == 0:
        liquidity_status = "ZERO_NOT_UNKNOWN"
    clocks_separate = (
        record.get("provider_observation_time") != record.get("provider_retrieved_at")
        or record.get("provider_observation_time") is None
    ) and (
        record.get("provider_observation_time") != record.get("ingested_at")
        or record.get("provider_observation_time") is None
    )
    eligible_backtest_flag = bool(validated.get("eligible_for_provider_clock_backtest")) and classification == CLASS_PROVIDER
    return {
        "classification": classification,
        "validation_status": record.get("validation_status") or validated.get("validation_status"),
        "reject_reasons": reasons,
        "liquidity_status": liquidity_status,
        "clocks_separate": clocks_separate,
        "eligible_for_provider_clock_backtest": eligible_backtest_flag,
        "provider_observation_time": validated.get("provider_observation_time"),
        "provider_retrieved_at": record.get("provider_retrieved_at"),
        "ingested_at": record.get("ingested_at"),
        "observation_time_source": CLOCK_PROVIDER if classification == CLASS_PROVIDER else (
            CLOCK_INGEST_ONLY if classification == CLASS_INGEST else validated.get("observation_time_source")
        ),
    }


def historical_evaluation_gate(observations: list[dict[str, Any]], *, token: dict[str, Any] | None = None) -> dict[str, Any]:
    """Two provider-timestamped prints are necessary but not sufficient."""

    assessed = [evaluate_against_contract(row) for row in observations]
    provider_n = sum(1 for row in assessed if row["classification"] == CLASS_PROVIDER)
    necessary = provider_n >= 2
    payload = token or {
        "mint": (observations[0].get("token_mint") if observations else None),
        "tracked_pool": observations[0].get("pair_address") if observations else None,
        "pair_address": observations[0].get("pair_address") if observations else None,
        "last_discovered_at": None,
        "snapshots": snapshots_for_stage30(observations),
        "opportunities": [],
    }
    evaluation = evaluate_token(payload)
    sufficient_for_strategy_backtest = False
    return {
        "provider_timestamped_count": provider_n,
        "necessary_two_provider_timestamped": necessary,
        "sufficient_for_strategy_backtest": sufficient_for_strategy_backtest,
        "stage30_eligible": bool(evaluation.get("eligible")),
        "stage30_reasons": evaluation.get("reasons"),
        "invented_returns": False,
        "note": (
            "At least two PROVIDER_TIMESTAMPED observations are necessary but not sufficient "
            "for valid strategy backtesting."
        ),
    }


def timestamped_source_assessment() -> dict[str, Any]:
    """Local documentation only. Does not perform HTTP or RPC."""

    comparison = provider_endpoint_comparison()
    contract = load_provider_contract()
    listed = contract["timestamped_solana_trade_history_sources_offline_assessment"]["sources"]
    return {
        "network_requests": False,
        "endpoint_comparison": comparison,
        "contract_sources": listed,
        "only_authoritative_trade_clock_in_local_code": "geckoterminal_trades.attributes.block_timestamp",
        "dexscreener_token_pairs_authoritative": False,
        "solana_rpc_is_not_a_price_clock": True,
    }


def write_contract_if_missing() -> Path:
    path = provider_contract_path()
    if not path.exists():
        raise FileNotFoundError(f"Stage 36 contract must exist at {path}")
    return path
