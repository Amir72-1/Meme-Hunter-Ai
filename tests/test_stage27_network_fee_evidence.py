"""Stage 27 offline network and priority fee evidence. No RPC."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.database import get_session_factory
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage25_paper_decision import COST_UNKNOWN, HISTORICAL_ONLY
from app.services.stage26_readiness_checklist import (
    BLOCKED,
    FAIL,
    PASS,
    UNKNOWN,
    compose_readiness_checklist,
    paper_readiness_checklist,
)
from app.services.stage27_network_fee_evidence import (
    DOCUMENTED_ESTIMATE,
    DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS,
    HISTORICAL_ONLY as FEE_HISTORICAL,
    INTENDED_SCENARIO,
    MICRO_LAMPORTS_PER_LAMPORT,
    PUMPSWAP_STRUCTURE,
    UNSUPPORTED,
    VERIFIED_OBSERVATION,
    calculate_base_fee_lamports,
    calculate_priority_fee_lamports,
    compose_network_fee_evidence,
    run_stage27_network_fee_evidence,
)

OTHER = "Other1111111111111111111111111111111111113"
NOW = datetime(2026, 11, 22, 19, 30, tzinfo=timezone.utc)


def _historical_cost() -> dict:
    return {
        "status": HISTORICAL_ONLY,
        "fee_config_revision": "POST_EXOTIC",
        "slot": 472647917,
        "slot_observed_at": "2026-11-22T18:51:50+00:00",
        "fee_tier": {"index": 10, "lp_fee_bps": 20, "protocol_fee_bps": 5, "creator_fee_bps": 50},
        "estimated_round_trip_loss": "0.0148888",
        "network_fee": "UNKNOWN",
        "priority_fee": "UNKNOWN",
        "future_slippage": "UNKNOWN",
    }


def _research() -> dict:
    return {
        "summary": {
            "token_address": GATO_MINT,
            "tracked_pool": GATO_POOL,
            "pair_address": GATO_POOL,
            "liquidity_usd": 25000.0,
            "price_usd": 0.02,
            "security_status": "scored",
            "security_confidence": 0.8,
            "security_completeness": 0.8,
            "security_band": "LOW",
            "security_score": 20.0,
            "identity_status": "VERIFIED",
            "identity_matches_tracked_pool": True,
        },
        "security": {"latest": {"status": "scored", "confidence": 0.8, "completeness": 0.8, "risk_band": "LOW", "risk_score": 20.0, "unknown_categories": [], "scanned_at": NOW}},
        "identity": {"status": "VERIFIED", "latest": {"matches_tracked_pool": True, "verified_at": NOW.isoformat(), "pool_address": GATO_POOL}},
        "quote": {
            "status": "ACCEPTED",
            "freshness_basis": "PROVIDER_TIMESTAMP",
            "market_observed_at": NOW.isoformat(),
            "quote_age_seconds": 12.0,
            "pair_address": GATO_POOL,
            "liquidity_usd": 25000.0,
            "price_usd": 0.02,
        },
        "snapshots": [{"pair_address": GATO_POOL}],
    }


def _book() -> dict:
    return {
        "initialized": True,
        "unreadable": False,
        "cash_available_usd": "80",
        "starting_cash_usd": "100",
        "open_positions": 1,
        "position_cost_basis_usd": "20",
        "daily_realized_loss_usd": "0",
        "max_open_positions": 3,
    }


def _verified_obs(**overrides) -> dict:
    payload = {
        "mint": GATO_MINT,
        "pool": GATO_POOL,
        "scenario": INTENDED_SCENARIO,
        "signature_count": 2,
        "fee_per_signature_lamports": 5000,
        "compute_unit_limit": 200_000,
        "compute_unit_price_micro_lamports": 1,
        "instruction_composition": PUMPSWAP_STRUCTURE,
        "transaction_version": 0,
        "evidence_status": VERIFIED_OBSERVATION,
        "current_applicability": True,
        "observation_source": "injected_test_observation",
        "observation_slot": 472647917,
        "observation_timestamp": "2026-11-22T18:51:50+00:00",
        "evidence_confidence": 0.9,
        "historical": False,
    }
    payload.update(overrides)
    return payload


def test_missing_signature_count() -> None:
    out = compose_network_fee_evidence(GATO_MINT, observation={"fee_per_signature_lamports": 5000}, cost=_historical_cost())
    assert out["base_fee"]["status"] == UNKNOWN
    assert out["base_fee"]["lamports"] == UNKNOWN
    assert "signature_count" in out["base_fee"]["missing_inputs"]
    assert out["checklist"]["network_fee_estimated"]["result"] == UNKNOWN
    assert out["executable_quote"] is False


def test_missing_fee_per_signature_evidence() -> None:
    out = compose_network_fee_evidence(
        GATO_MINT,
        observation={"signature_count": 1},
        use_documented_signature_rate=False,
        cost=_historical_cost(),
    )
    assert out["base_fee"]["lamports"] == UNKNOWN
    assert "fee_per_signature_lamports" in out["base_fee"]["missing_inputs"]
    assert out["documented_fee_per_signature"]["status"] == DOCUMENTED_ESTIMATE
    assert out["documented_fee_per_signature"]["is_measured_transaction_fee"] is False


def test_missing_compute_unit_limit() -> None:
    out = compose_network_fee_evidence(
        GATO_MINT,
        observation={"compute_unit_price_micro_lamports": 1000},
        cost=_historical_cost(),
    )
    assert out["priority_fee"]["status"] == UNKNOWN
    assert out["priority_fee"]["lamports"] == UNKNOWN
    assert "compute_unit_limit" in out["priority_fee"]["missing_inputs"]
    assert out["priority_fee"]["zero_not_assumed"] is True


def test_missing_compute_unit_price() -> None:
    out = compose_network_fee_evidence(
        GATO_MINT,
        observation={"compute_unit_limit": 200_000},
        cost=_historical_cost(),
    )
    assert out["priority_fee"]["lamports"] == UNKNOWN
    assert "compute_unit_price_micro_lamports" in out["priority_fee"]["missing_inputs"]
    assert out["checklist"]["priority_fee_estimated"]["result"] == UNKNOWN


def test_micro_lamport_rounding() -> None:
    tiny = calculate_priority_fee_lamports(1, 1)
    assert tiny["lamports"] == 1
    exact = calculate_priority_fee_lamports(MICRO_LAMPORTS_PER_LAMPORT, 1)
    assert exact["lamports"] == 1
    overflow = calculate_priority_fee_lamports(1_000_001, 1)
    assert overflow["lamports"] == 2
    typical = calculate_priority_fee_lamports(200_000, 5000)
    assert typical["lamports"] == 1000
    base = calculate_base_fee_lamports(2, DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS)
    assert base["lamports"] == 10_000


def test_unsupported_transaction_structure() -> None:
    out = compose_network_fee_evidence(
        GATO_MINT,
        observation=_verified_obs(instruction_composition="system_transfer"),
        cost=_historical_cost(),
    )
    assert out["transaction_structure"]["status"] == UNSUPPORTED
    assert out["base_fee"]["status"] == UNSUPPORTED
    assert out["checklist"]["network_fee_estimated"]["result"] == FAIL
    assert out["checklist"]["priority_fee_estimated"]["result"] == FAIL


def test_historical_observations() -> None:
    out = compose_network_fee_evidence(
        GATO_MINT,
        observation=_verified_obs(historical=True, current_applicability=False, evidence_status=FEE_HISTORICAL),
        cost=_historical_cost(),
    )
    assert out["base_fee"]["status"] == FEE_HISTORICAL
    assert out["historical_versus_current"] == "HISTORICAL_ONLY"
    assert out["checklist"]["network_fee_estimated"]["result"] == UNKNOWN
    assert out["checklist"]["expected_cost_not_understated"]["result"] == FAIL
    assert out["executable_quote"] is False


def test_wrong_token_fee_evidence() -> None:
    out = compose_network_fee_evidence(OTHER, observation=_verified_obs(), cost={"status": COST_UNKNOWN})
    assert out["applicability"]["reason"] == "WRONG_TOKEN"
    assert out["applicability"]["gato_fees_not_transferred"] is True
    assert out["checklist"]["network_fee_estimated"]["result"] == FAIL
    assert out["round_trip"]["historical_pool_trading_fees"] == UNKNOWN


def test_partial_round_trip_cost() -> None:
    out = compose_network_fee_evidence(GATO_MINT, observation=None, cost=_historical_cost())
    trip = out["round_trip"]
    assert trip["complete_total"] is None
    assert trip["collapsed_unknown_into_total"] is False
    assert "historical_pool_trading_fees" in trip["known_components"]
    assert "buy_transaction_network_fee" in trip["missing_components"]
    assert "buy_transaction_priority_fee" in trip["missing_components"]
    assert "future_slippage" in trip["missing_components"]
    assert trip["buy_transaction_network_fee"] == UNKNOWN
    assert trip["future_slippage"] == UNKNOWN
    assert out["checklist"]["expected_cost_not_understated"]["result"] == FAIL
    assert out["documented_fee_per_signature"]["status"] == DOCUMENTED_ESTIMATE


def test_no_network_calls() -> None:
    session = get_session_factory()()
    try:
        payload = paper_readiness_checklist(session, GATO_MINT, preview_fn=lambda **_k: {"status": "BLOCKED"})
    finally:
        session.close()
    evidence = payload["network_fee_evidence"]
    assert evidence["live_solana_rpc"] is False
    assert evidence["external_request"] is False
    assert payload["live_solana_rpc"] is False


def test_no_database_writes(client: TestClient) -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    response = client.get(f"/api/v1/paper/readiness-checklist/{GATO_MINT}")
    assert response.status_code == 200
    body = response.json()
    assert body["wrote_database"] is False
    assert body["network_fee_evidence"]["wrote_database"] is False
    after = live.stat().st_mtime if live.exists() else None
    assert after == before


def test_no_executable_quote_promotion() -> None:
    complete = compose_network_fee_evidence(GATO_MINT, observation=_verified_obs(), cost=_historical_cost())
    assert complete["checklist"]["network_fee_estimated"]["result"] == PASS
    assert complete["checklist"]["priority_fee_estimated"]["result"] == PASS
    assert complete["executable_quote"] is False
    assert complete["trading_authorized"] is False
    checklist = compose_readiness_checklist(
        mint=GATO_MINT,
        research=_research(),
        cost=_historical_cost(),
        now=NOW,
        portfolio=_book(),
        fee_evidence=complete,
    )
    assert checklist["executable_quote"] is False
    assert checklist["trading_authorized"] is False
    net = next(item for item in checklist["items"] if item["id"] == "network_fee_estimated")
    assert net["result"] == PASS
    expected = next(item for item in checklist["items"] if item["id"] == "expected_cost_not_understated")
    assert expected["result"] == PASS
    assert checklist["overall"] != "RESEARCH_READY" or checklist["trading_authorized"] is False


def test_default_gato_still_blocked() -> None:
    out = compose_readiness_checklist(
        mint=GATO_MINT,
        research=_research(),
        cost=_historical_cost(),
        now=NOW,
        portfolio=_book(),
    )
    net = next(item for item in out["items"] if item["id"] == "network_fee_estimated")
    prio = next(item for item in out["items"] if item["id"] == "priority_fee_estimated")
    expected = next(item for item in out["items"] if item["id"] == "expected_cost_not_understated")
    assert net["result"] == UNKNOWN
    assert prio["result"] == UNKNOWN
    assert expected["result"] == FAIL
    assert out["overall"] == BLOCKED
    assert out["network_fee_evidence"]["base_fee"]["lamports"] == UNKNOWN


def test_stage27_report(tmp_path: Path) -> None:
    settings = get_settings()
    assert settings.paper_auto_entry_enabled is False
    assert settings.paper_auto_exit_enabled is False
    envelope = run_stage27_network_fee_evidence(
        settings=settings,
        workdir=tmp_path,
        gato_cost=_historical_cost(),
        other_cost={"status": COST_UNKNOWN},
    )
    assert envelope["mode"] == "PAPER_ONLY"
    assert envelope["catalog_unchanged"] is True
    assert envelope["executable_quote"] is False
    assert envelope["trading_authorized"] is False
    assert envelope["inventory"]["found_signature_count"] is False
    assert envelope["inventory"]["fabricated_observations"] is False
    assert envelope["gato"]["round_trip"]["complete_total"] is None
    assert envelope["other_token"]["applicability"]["gato_fees_not_transferred"] is True
    assert envelope["safety_preflight"]["ok"] is True
