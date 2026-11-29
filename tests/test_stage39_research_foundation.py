"""Stage 39 offline liquidity framework and mocked collection. No live HTTP."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage39_research_foundation import (
    CLASS_INGEST,
    CLASS_INVALID,
    CLASS_MISSING,
    CLASS_ONCHAIN,
    CLASS_PROVIDER,
    PROPOSED_ALIGNMENT_TOLERANCE_SECONDS,
    align_price_and_liquidity,
    classify_liquidity_evidence,
    isolated_engine,
    persist_liquidity,
    plan_requests,
    run_stage39_research_foundation,
)
from app.timeutil import utc_now

NOW = utc_now() - timedelta(seconds=8)
OTHER = "OtherPool11111111111111111111111111111111"


def _liq(**kwargs) -> dict:
    base = {
        "token_mint": GATO_MINT,
        "chain": "solana",
        "pool_address": GATO_POOL,
        "expected_mint": GATO_MINT,
        "expected_pool": GATO_POOL,
        "liquidity_usd": 1000.0,
        "provider": "geckoterminal",
        "source_observation_time": NOW,
        "retrieved_at": NOW + timedelta(seconds=2),
        "ingested_at": NOW + timedelta(seconds=3),
        "timestamp_provenance": CLASS_PROVIDER,
        "evidence_kind": "MOCK",
    }
    base.update(kwargs)
    return base


def test_missing_liquidity_not_zero() -> None:
    out = classify_liquidity_evidence(_liq(liquidity_usd=None, source_observation_time=None))
    assert out["classification"] == CLASS_MISSING
    assert out["liquidity_usd"] is None
    assert out["liquidity_usd"] != 0
    assert "missing_liquidity" in out["missing_reasons"]


def test_invalid_liquidity() -> None:
    out = classify_liquidity_evidence(_liq(liquidity_usd=-5))
    assert out["classification"] == CLASS_INVALID
    assert "invalid_liquidity" in out["missing_reasons"]
    zero_fill = classify_liquidity_evidence(_liq(liquidity_usd=0, zero_explicitly_observed=False))
    assert zero_fill["classification"] == CLASS_INVALID


def test_legitimate_zero_liquidity() -> None:
    out = classify_liquidity_evidence(_liq(liquidity_usd=0, zero_explicitly_observed=True))
    assert out["classification"] in {CLASS_PROVIDER, CLASS_INGEST, CLASS_ONCHAIN}
    assert out["liquidity_usd"] == 0
    assert out["data_quality"] == "ZERO_RESERVE_EXPLICIT"


def test_wrong_pool_identity() -> None:
    out = classify_liquidity_evidence(_liq(pool_address=OTHER, expected_pool=GATO_POOL))
    assert out["classification"] == CLASS_INVALID
    assert out["identity_ok"] is False
    assert "wrong_pool" in out["missing_reasons"]


def test_timestamp_mismatch_and_future_leakage() -> None:
    price = {
        "chain": "solana",
        "token_mint": GATO_MINT,
        "pair_address": GATO_POOL,
        "provider_name": "geckoterminal",
        "provider_observation_time": NOW,
    }
    liq = classify_liquidity_evidence(_liq(source_observation_time=NOW + timedelta(hours=2), provider="geckoterminal"))
    out = align_price_and_liquidity(price, liq, proposed_tolerance_seconds=PROPOSED_ALIGNMENT_TOLERANCE_SECONDS)
    assert out["aligned"] is False
    assert "timestamp_mismatch" in out["reasons"]
    assert "future_data_leakage" in out["reasons"]
    assert out["attached_liquidity_usd"] is None
    assert out["production_thresholds_unchanged"] is True


def test_no_silent_dex_liquidity_on_gecko_price() -> None:
    price = {
        "chain": "solana",
        "token_mint": GATO_MINT,
        "pair_address": GATO_POOL,
        "provider_name": "geckoterminal",
        "provider_observation_time": NOW,
    }
    liq = classify_liquidity_evidence(_liq(provider="dexscreener", source_observation_time=NOW))
    out = align_price_and_liquidity(price, liq)
    assert out["aligned"] is False
    assert "cross_provider_silent_attach_forbidden" in out["reasons"]


def test_duplicate_observations(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "stage39.db")
    first = persist_liquidity(engine, classify_liquidity_evidence(_liq()))
    second = persist_liquidity(engine, classify_liquidity_evidence(_liq()))
    engine.dispose()
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["validation_status"] == "DUPLICATE"


def test_request_budget_exhaustion() -> None:
    tokens = [
        {"mint": f"m{i}", "pool": f"p{i}", "fingerprint": f"m{i}:p{i}", "provider": "geckoterminal", "newly_discovered": True}
        for i in range(20)
    ]
    plan = plan_requests(tokens, budget={"requests_per_day": 3, "per_provider": {"geckoterminal": 3}})
    assert plan["request_count"] == 3
    assert plan["budget_exhausted"] is True
    assert plan["live_collection"] is False


def test_multi_token_prioritization() -> None:
    tokens = [
        {"mint": "a", "pool": "pa", "fingerprint": "a", "watchlist": True, "provider": "geckoterminal"},
        {"mint": "b", "pool": "pb", "fingerprint": "b", "newly_discovered": True, "provider": "geckoterminal"},
        {"mint": "c", "pool": "pc", "fingerprint": "c", "already_collected": True, "newly_discovered": True, "provider": "geckoterminal"},
    ]
    plan = plan_requests(tokens, budget={"requests_per_day": 10, "per_provider": {"geckoterminal": 10}})
    assert plan["requested"][0]["mint"] == "b"
    assert plan["duplicate_suppressed"] >= 1
    assert all(row["mint"] != "c" for row in plan["requested"])


def test_onchain_vs_ingest_and_mock_kind() -> None:
    onchain = classify_liquidity_evidence(
        _liq(onchain_slot_verified=True, evidence_kind="GENUINE_PROVIDER", provider="solana_rpc_pumpswap_vaults")
    )
    ingest = classify_liquidity_evidence(_liq(source_observation_time=None, evidence_kind="MOCK"))
    assert onchain["classification"] == CLASS_ONCHAIN
    assert onchain["evidence_kind"] == "GENUINE_PROVIDER"
    assert ingest["classification"] == CLASS_INGEST
    assert ingest["evidence_kind"] == "MOCK"
    retrieval_as_clock = classify_liquidity_evidence(
        _liq(timestamp_backfill_source="retrieved_at", claim_provider_clock=True)
    )
    assert retrieval_as_clock["classification"] == CLASS_INVALID


def test_offline_run_protects_production_and_writes_deliverables(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_before = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    with patch("httpx.Client") as client:
        out = run_stage39_research_foundation(settings=get_settings(), workdir=tmp_path)
    assert client.called is False
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_after = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    assert before == after
    assert out["catalog_unchanged"] is True
    assert out["live_http"] is False
    assert out["scheduler_started"] is False
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["stage34_remaining_get_spent"] is False
    assert dex_after.get("attempt_count") == dex_before.get("attempt_count")
    assert (tmp_path / "report.json").exists()
    assert (tmp_path / "liquidity_contract.json").exists()
    assert (tmp_path / "provider_capability_matrix.json").exists()
    assert (tmp_path / "collection_plan.json").exists()
    assert (tmp_path / "stage39.db").exists()
    prior = out["prior_evidence"]
    assert prior["stage37"]["preserved_timestamp_ok"] is True
    assert prior["stage38"]["preserved_timestamp_ok"] is True
    assert prior["stage37"]["official_confirmation_supplied"] is False
    assert prior["stage38"]["official_confirmation_supplied"] is False
    assert prior["stage37"]["trade_id"]
    assert prior["stage38"]["trade_id"]
    assert prior["stage37"]["trade_id"] != prior["stage38"]["trade_id"]
    assert out["simulations"]["workloads"]["10"]["universe"] == 10
    assert out["simulations"]["workloads"]["100"]["universe"] == 100
    assert out["simulations"]["workloads"]["500"]["universe"] == 500
    assert out["research_eligibility"]["sufficient_for_strategy_backtest"] is False
    assert out["gato_trade_liquidity"]["classification"] == CLASS_MISSING
    assert out["sti"]["activated"] is False
