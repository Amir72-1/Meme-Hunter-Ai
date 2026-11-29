from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.services.stage46_early_discovery import provider_coverage
from app.services.stage47_continuous_agent import (
    AUTHORIZATION,
    STAGE47B_AUTHORIZATION,
    ContinuousAgent,
    assess_research_security,
    budget_feasibility,
    can_accept_candidate,
    classify_token2022,
    decide_research,
    dispatch_stage47_campaign,
    priority_components,
    run_stage47_offline,
    selection_comparison,
)

POOL_A = "7iVCXQn4u6tiTEfNVqbWSEsRdEi69E9oYsSMiepuECwi"
POOL_B = "AHXPnZx4Gj9qbKCigoyT7S619bdtWne3eJ8x5mojkQqj"
MINT_A = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
MINT_B = "9aDfdcvpTVVLmfeJLEg1b4yj8fKFMxVS2mqqVHHRUjcZ"
WSOL = "So11111111111111111111111111111111111111112"
NOW = datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc)


def _pool(address: str, mint: str, created: str, liquidity: float) -> dict:
    return {
        "pool_address": address,
        "pool_address_valid": True,
        "base_token_mint": mint,
        "base_token_mint_valid": True,
        "quote_token_mint": WSOL,
        "pool_created_at": created,
        "token_created_at": "UNKNOWN",
        "dex": "Pump.fun",
        "price_usd": 0.01,
        "fdv_usd": 100.0,
        "market_cap_usd": "UNKNOWN",
        "reserve_in_usd": liquidity,
        "transactions": {"h1": {"buys": 4, "sells": 3, "buyers": 2, "sellers": 2}},
        "future_price_change_pct": 500.0,
    }


def _mint_payload(*extensions: dict) -> dict:
    return {
        "result": {
            "context": {"slot": 1},
            "value": {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": {
                    "program": "spl-token-2022",
                    "parsed": {
                        "type": "mint",
                        "info": {
                            "decimals": 6,
                            "mintAuthority": None,
                            "freezeAuthority": None,
                            "supply": "1",
                            "isInitialized": True,
                            "extensions": list(extensions),
                        },
                    },
                },
            },
        }
    }


def _ready_extensions() -> dict:
    return {"parser_complete": True, "blocks_research_entry": False, "security_blocked": False, "extensions": {}}


def test_offline_preflight_stays_stopped_and_preserves_stage46(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    contract = Path("data/stage46_offline/discovery_contract.json").read_bytes()
    ledger = Path("data/stage46_offline/request_ledger_v2.json").read_bytes()

    def refuse(*_args, **_kwargs):
        raise AssertionError("provider request")

    monkeypatch.setattr(httpx.Client, "request", refuse)
    monkeypatch.setattr(httpx.AsyncClient, "request", refuse)
    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        dispatch_stage47_campaign(AUTHORIZATION)
    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        dispatch_stage47_campaign("CONFIRM_STAGE47B_OPERATIONAL_WORKER_PILOT")
    with pytest.raises(RuntimeError, match="OPERATOR_ACTION_REQUIRED"):
        dispatch_stage47_campaign(STAGE47B_AUTHORIZATION)
    with pytest.raises(RuntimeError, match="AWAITING_LIVE_AUTHORIZATION"):
        run_stage47_offline(tmp_path, execute_live=True)
    report = run_stage47_offline(tmp_path)
    assert report["agent_state"] == "STOPPED"
    assert report["scheduling_enabled"] is False
    assert report["live_http_executed"] is False
    assert report["preserved_quote_changes_percent"]["NN"] == -91.16
    assert report["quote_changes_are_executable_returns"] is False
    assert report["order_placed"] is False
    for name in (
        "agent_contract.json",
        "scheduler_contract.json",
        "provider_budget_contract.json",
        "security_contract.json",
        "narrative_monitoring_contract.json",
        "campaign_manifest.json",
        "request_ledger.json",
        "recovery_contract.json",
        "evaluation_contract.json",
        "stage47.db",
    ):
        assert (tmp_path / name).is_file()
    manifest = json.loads((tmp_path / "campaign_manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_sha256"]
    assert manifest["executed"] is False
    assert Path("data/stage46_offline/discovery_contract.json").read_bytes() == contract
    assert Path("data/stage46_offline/request_ledger_v2.json").read_bytes() == ledger
    assert provider_coverage()["geckoterminal_new_pools"]["coverage"] == "DOCUMENTED_NOT_LIVE_VERIFIED"


def test_agent_controls_budget_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.stage47_continuous_agent.BUDGETS", {"gecko": 1, "solana_rpc": 3, "news_rss": 1, "social": 0})
    agent = ContinuousAgent(tmp_path)
    assert agent.status()["state"] == "STOPPED"
    assert agent.status()["scheduling_enabled"] is False
    with pytest.raises(RuntimeError, match="AGENT_STOPPED"):
        agent.reserve("g1", provider="gecko", method="GET", purpose="discover", clock=NOW)
    agent.start(clock=NOW)
    assert agent.heartbeat(clock=NOW)["last_heartbeat"] is not None
    agent.reserve("g1", provider="gecko", method="GET", purpose="discover", clock=NOW)
    with pytest.raises(RuntimeError, match="DUPLICATE_DISPATCH"):
        agent.reserve("g2", provider="gecko", method="GET", purpose="discover", clock=NOW)
    with pytest.raises(RuntimeError, match="BUDGET_EXHAUSTED"):
        agent.reserve("g3", provider="gecko", method="GET", purpose="discover-later", clock=NOW)
    agent.reserve("s1", provider="solana_rpc", method="getAccountInfo", purpose="mint-1", clock=NOW)
    with pytest.raises(RuntimeError, match="RPC_SPACING"):
        agent.reserve("s2", provider="solana_rpc", method="getTokenLargestAccounts", purpose="holders-1", clock=NOW + timedelta(seconds=0.5))
    agent.reserve("s2", provider="solana_rpc", method="getTokenLargestAccounts", purpose="holders-1", clock=NOW + timedelta(seconds=10))
    recorded = agent.record_result("s2", http_status=429, retry_after_seconds=30, clock=NOW + timedelta(seconds=10))
    assert recorded["automatic_retry"] is False
    with pytest.raises(RuntimeError, match="RATE_LIMIT_COOLDOWN"):
        agent.reserve("s3", provider="solana_rpc", method="getTokenLargestAccounts", purpose="holders-2", clock=NOW + timedelta(seconds=12))
    agent.fail_closed("s1", "process restart", clock=NOW + timedelta(seconds=3))
    with pytest.raises(RuntimeError, match="NOT_RETRYABLE"):
        agent.record_result("s1", http_status=200, clock=NOW + timedelta(seconds=5))
    with pytest.raises(RuntimeError, match="DUPLICATE_DISPATCH"):
        agent.reserve("s1b", provider="solana_rpc", method="getAccountInfo", purpose="mint-1", clock=NOW + timedelta(seconds=40))
    agent.emergency_stop(clock=NOW)
    with pytest.raises(RuntimeError, match="EMERGENCY_STOP"):
        agent.reserve("n1", provider="news_rss", method="GET", purpose="feed", clock=NOW)
    stopped = agent.clear_emergency(clock=NOW)
    assert stopped["state"] == "STOPPED"
    assert stopped["scheduling_enabled"] is False
    jobs = agent.plan_jobs(clock=NOW)
    assert jobs
    assert all(job["execute"] is False for job in jobs)


def test_security_ready_path_and_token2022_gap() -> None:
    evidence = {
        "mint_authority_status": "VERIFIED_REVOKED",
        "freeze_authority_status": "VERIFIED_REVOKED",
        "holder_concentration": "distributed",
    }
    ready = assess_research_security(evidence, _ready_extensions())
    assert ready["safe"] is False
    assert ready["token_account_sample_is_not_safe"] is True
    assert "beneficial_ownership" in ready["missing"]
    owner_ready = assess_research_security(
        {**evidence, "beneficial_ownership": "verified_owner", "owner_concentration": "distributed"},
        _ready_extensions(),
    )
    assert owner_ready["safe"] is True
    assert owner_ready["execution_ready"] is False
    decision = decide_research(
        {"pool_address": POOL_A, "reserve_in_usd": 1000},
        owner_ready,
        observations=2,
        decided_at="2026-11-26T18:00:00+00:00",
    )
    assert decision["decision"] == "PAPER_ENTRY_CANDIDATE"
    assert decision["order_placed"] is False
    incomplete = assess_research_security({**evidence, "holder_concentration": "UNKNOWN"}, _ready_extensions())
    assert incomplete["safe"] is False
    waiting = decide_research(
        {"pool_address": POOL_A, "reserve_in_usd": 1000},
        incomplete,
        observations=4,
        decided_at="2026-11-26T18:00:00+00:00",
    )
    assert waiting["decision"] == "REQUEST_MORE_EVIDENCE"
    revoked_only = assess_research_security(
        {"mint_authority_status": "VERIFIED_REVOKED", "freeze_authority_status": "VERIFIED_REVOKED", "holder_concentration": "UNKNOWN"},
        _ready_extensions(),
    )
    assert revoked_only["safe"] is False
    benign = classify_token2022(
        MINT_A,
        _mint_payload(
            {"extension": "metadataPointer", "state": {"authority": None, "metadataAddress": MINT_A}},
            {"extension": "tokenMetadata", "state": {"mint": MINT_A, "name": "beer", "symbol": "beer", "updateAuthority": None}},
        ),
    )
    assert benign["extensions"]["transferFeeConfig"] == "ABSENT"
    assert benign["extensions"]["permanentDelegate"] == "ABSENT"
    assert benign["blocks_research_entry"] is False
    assert benign["safe"] is False
    hooked = classify_token2022(
        MINT_A,
        _mint_payload({"extension": "permanentDelegate", "state": {"delegate": POOL_A}}),
    )
    assert hooked["security_blocked"] is True
    blocked = assess_research_security(evidence, hooked)
    assert blocked["safe"] is False
    assert blocked["security_blocked"] is True
    rejected = decide_research({"pool_address": POOL_A, "reserve_in_usd": 1000}, blocked, observations=2, decided_at="2026-11-26T18:00:00+00:00")
    assert rejected["decision"] == "REJECT"


def test_priority_ignores_future_outcomes_and_budget_math() -> None:
    early = _pool(POOL_A, MINT_A, "2026-11-26T17:43:06Z", 10)
    later = _pool(POOL_B, MINT_B, "2026-11-26T17:50:00Z", 5000)
    first = priority_components(early)
    second = priority_components({**early, "future_price_change_pct": -91.16})
    assert first == second
    compared = selection_comparison([early, later])
    assert compared["future_outcomes_used"] is False
    assert compared["chronological_cohort"][0] == POOL_A
    assert compared["priority_cohort"][0] == POOL_B
    assert compared["selection_bias_measured"] is True
    plan = budget_feasibility()
    assert plan["fits_discovery_plus_core_followups"] is True
    assert plan["hourly_replacement_for_24h_fits"] is False
    assert plan["monetary_cost"] == "UNKNOWN"
    assert can_accept_candidate(monitoring_remaining=2, followups=3) is False
    assert can_accept_candidate(monitoring_remaining=3, followups=3) is True
