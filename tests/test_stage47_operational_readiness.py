"""Accelerated offline day for Stage 47. Mock providers only. No network and no live ledger writes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.services.news_collector import DEFAULT_RSS_FEEDS
from app.services.stage47_continuous_agent import (
    BUDGETS,
    ContinuousAgent,
    GECKO_MAX,
    NEWS_MAX,
    RPC_MAX,
    RPC_SPACING_SECONDS,
    SOCIAL_MAX,
    assess_research_security,
    budget_feasibility,
    campaign_manifest,
    can_accept_candidate,
    decide_research,
    isolated_stage47_dir,
)
from tools.readonly_audit_preview import classify

START = datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc)
HOST = "improving-alike-eventually-agrees.trycloudflare.com"


def _record(agent: ContinuousAgent, call_id: str, clock: datetime, *, status: int = 200, retry_after: float | None = None) -> None:
    agent.record_result(call_id, http_status=status, retry_after_seconds=retry_after, clock=clock)


def test_no_autonomous_worker_and_preview_cannot_start_one(tmp_path):
    agent = ContinuousAgent(tmp_path)
    status = agent.start(clock=START)
    assert status["state"] == "RUNNING"
    assert status["scheduling_enabled"] is False
    assert status["live_http"] is False
    jobs = agent.plan_jobs(clock=START)
    assert jobs
    assert all(job["execute"] is False for job in jobs)
    assert "expires_at" not in status
    action, detail = classify("POST", "/api/v1/research/stage47", HOST, HOST)
    assert action == "deny" and detail == "method"
    get_action, _ = classify("GET", "/api/v1/research/stage47", HOST, HOST)
    assert get_action == "proxy"


def test_accelerated_day_respects_budgets_spacing_stop_and_restart(tmp_path):
    agent = ContinuousAgent(tmp_path)
    clock = START
    agent.start(clock=clock)
    agent.heartbeat(clock=clock)

    agent.reserve("rpc-1", provider="solana_rpc", method="getAccountInfo", purpose="mint-1", clock=clock)
    with pytest.raises(RuntimeError, match="RPC_SPACING"):
        agent.reserve(
            "rpc-2",
            provider="solana_rpc",
            method="getTokenLargestAccounts",
            purpose="holders-1",
            clock=clock + timedelta(seconds=RPC_SPACING_SECONDS - 0.1),
        )
    _record(agent, "rpc-1", clock, status=429, retry_after=30)
    with pytest.raises(RuntimeError, match="RATE_LIMIT_COOLDOWN"):
        agent.reserve(
            "rpc-retry",
            provider="solana_rpc",
            method="getAccountInfo",
            purpose="mint-1-retry",
            clock=clock + timedelta(seconds=10),
        )
    clock = clock + timedelta(seconds=31)
    agent.reserve("rpc-2", provider="solana_rpc", method="getTokenLargestAccounts", purpose="holders-1", clock=clock)
    agent.fail_closed("rpc-2", "process stopped before the response", clock=clock)
    with pytest.raises(RuntimeError, match="NOT_RETRYABLE"):
        _record(agent, "rpc-2", clock)

    agent.reserve("news-1", provider="news_rss", method="GET", purpose="coindesk-hour-0", clock=clock)
    _record(agent, "news-1", clock)
    with pytest.raises(RuntimeError, match="DUPLICATE_DISPATCH"):
        agent.reserve("news-1b", provider="news_rss", method="GET", purpose="coindesk-hour-0", clock=clock)
    with pytest.raises(RuntimeError, match="BUDGET_EXHAUSTED"):
        agent.reserve("social-1", provider="social", method="GET", purpose="reddit", clock=clock)

    decision = decide_research(
        {"pool_address": "pool-1", "reserve_in_usd": 100},
        assess_research_security(None),
        observations=1,
        decided_at=clock.isoformat(),
    )
    assert decision["order_placed"] is False
    assert decision["decision"] != "PAPER_ENTRY_CANDIDATE"

    stopped = agent.stop(clock=clock)
    assert stopped["state"] == "STOPPED"
    assert stopped["scheduling_enabled"] is False
    with pytest.raises(RuntimeError, match="AGENT_STOPPED"):
        agent.reserve("gecko-after-stop", provider="gecko", method="GET", purpose="discover-after-stop", clock=clock)

    agent.start(clock=clock)
    for index in range(GECKO_MAX):
        call_id = f"gecko-{index}"
        agent.reserve(call_id, provider="gecko", method="GET", purpose=f"job-{index}", clock=clock)
        _record(agent, call_id, clock)
        if index % 4 == 0:
            agent.heartbeat(clock=clock)
        clock += timedelta(minutes=15)
    with pytest.raises(RuntimeError, match="BUDGET_EXHAUSTED"):
        agent.reserve("gecko-extra", provider="gecko", method="GET", purpose="job-extra", clock=clock)

    # rpc-1 is already counted. Fill through the shared 40-request cap.
    for index in range(2, RPC_MAX):
        clock += timedelta(seconds=RPC_SPACING_SECONDS)
        call_id = f"rpc-fill-{index}"
        agent.reserve(call_id, provider="solana_rpc", method="getAccountInfo", purpose=f"rpc-{index}", clock=clock)
        _record(agent, call_id, clock)
    with pytest.raises(RuntimeError, match="BUDGET_EXHAUSTED"):
        agent.reserve("rpc-extra", provider="solana_rpc", method="getAccountInfo", purpose="rpc-extra", clock=clock)

    for index in range(1, NEWS_MAX):
        clock += timedelta(seconds=10)
        call_id = f"news-fill-{index}"
        agent.reserve(call_id, provider="news_rss", method="GET", purpose=f"feed-{index}", clock=clock)
        _record(agent, call_id, clock)
    with pytest.raises(RuntimeError, match="BUDGET_EXHAUSTED"):
        agent.reserve("news-extra", provider="news_rss", method="GET", purpose="feed-extra", clock=clock)

    agent.emergency_stop(clock=clock)
    with pytest.raises(RuntimeError, match="EMERGENCY_STOP"):
        agent.reserve("after-emergency", provider="gecko", method="GET", purpose="should-fail", clock=clock)

    restored = ContinuousAgent(tmp_path)
    status = restored.status()
    assert status["state"] == "EMERGENCY_STOP"
    assert status["emergency_stop"] is True
    assert status["budgets_used"] == {"gecko": GECKO_MAX, "solana_rpc": RPC_MAX, "news_rss": NEWS_MAX, "social": 0}
    assert sum(status["budgets_used"].values()) == GECKO_MAX + RPC_MAX + NEWS_MAX + SOCIAL_MAX
    with pytest.raises(RuntimeError, match="EMERGENCY_STOP"):
        restored.start(clock=clock)


def test_budget_admission_security_and_manifest_are_unchanged():
    feasibility = budget_feasibility()
    assert feasibility["discovery_gets_per_day"] == 96
    assert feasibility["monitoring_reserve_gets"] == 54
    assert feasibility["fits_discovery_plus_core_followups"] is True
    assert feasibility["hourly_replacement_for_24h_fits"] is False
    assert feasibility["news_hourly_cycle_fits"] is True
    assert feasibility["monetary_cost"] == "UNKNOWN"
    assert sum(BUDGETS.values()) == 430
    assert can_accept_candidate(monitoring_remaining=2, followups=3) is False
    assert can_accept_candidate(monitoring_remaining=3, followups=3) is True
    assert len(DEFAULT_RSS_FEEDS) == 9

    incomplete = assess_research_security(
        {"mint_authority_status": "VERIFIED_REVOKED", "freeze_authority_status": "VERIFIED_REVOKED", "holder_concentration": "distributed", "safe": False},
        {"parser_complete": False, "security_blocked": False, "blocks_research_entry": False},
    )
    assert incomplete["safe"] is False
    ready = assess_research_security(
        {
            "mint_authority_status": "VERIFIED_REVOKED",
            "freeze_authority_status": "VERIFIED_REVOKED",
            "holder_concentration": "distributed",
            "safe": False,
        },
        {"parser_complete": True, "security_blocked": False, "blocks_research_entry": False, "extensions": {}},
    )
    assert ready["safe"] is False
    assert ready["token_account_sample_is_not_safe"] is True
    assert ready["stage46_interpreter_requires_preseeded_safe"] is True

    manifest = campaign_manifest()
    stored = json.loads((isolated_stage47_dir() / "campaign_manifest.json").read_text(encoding="utf-8"))
    assert stored["manifest_sha256"] == manifest["manifest_sha256"]
    ledger = json.loads((isolated_stage47_dir() / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["attempt_count"] == 0
    assert ledger["dispatched"] is False
