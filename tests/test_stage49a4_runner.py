import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.stage49a4_evidence import (
    authorize_evidence,
    execute_evidence,
    release_unsent_reservation,
    validate_manifest,
)
from app.services.stage49a4_runner import (
    EVIDENCE_AUTHORIZATION_PHRASE,
    GenuineProvider,
    ProspectiveRunner,
    ScriptedProvider,
    accounting_invariant,
    assess_observation,
    campaign_proposal,
    default_database,
    dispatch_pending_evidence,
    dispatch_stage49b,
    initialize_campaign,
    monitoring_requirement,
    pending_evidence_plan,
    reconcile_portfolio,
    revised_stage49b_manifest,
    sol_usd_evidence_requirements,
    stage49b_capacity_review,
)
from app.services.stage49_paper import campaign_proposal as stage49b_proposal
from app.services.stage49_paper import current_ownership_observation

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
MINT = "MintA111111111111111111111111111111111111"
POOL = "PoolA111111111111111111111111111111111111"
MINT_B = "MintB111111111111111111111111111111111111"
POOL_B = "PoolB111111111111111111111111111111111111"


def _obs(**overrides):
    payload = {
        "mint": MINT,
        "pool": POOL,
        "symbol": "alpha",
        "price_usd": "1",
        "reserve_usd": "20000",
        "buys": 8,
        "sells": 3,
        "buyers": 6,
        "observed_at": 1,
        "security_available": True,
        "identity_verified": True,
        "owners_verified": True,
        "costs_known": True,
        "mint_authority": "VERIFIED_REVOKED",
        "freeze_authority": "VERIFIED_REVOKED",
        "liquidity_withdraw_authority": "VERIFIED_REVOKED",
        "supply": "100",
        "accounts": [
            {"token_account": f"acct-{index}", "owner": f"wallet-{index}", "owner_verified": True, "share": "0.02", "amount": "2"}
            for index in range(5)
        ],
    }
    payload.update(overrides)
    return payload


def _campaign(tmp_path: Path, responses: list[dict], **kwargs):
    path = tmp_path / "prospective.db"
    initialize_campaign(
        path,
        now=START,
        spacing_seconds=kwargs.pop("spacing_seconds", 0),
        budgets=kwargs.pop("budgets", {"gecko": 400, "solana_rpc": 20, "news_rss": 4}),
        duration_seconds=kwargs.pop("duration_seconds", 7200),
        strategy=kwargs.pop("strategy", "balanced"),
    )
    runner = ProspectiveRunner(path, ScriptedProvider(responses), **kwargs)
    return path, runner


def _advance(runner: ProspectiveRunner, ticks: int, step: int = 300):
    now = START
    results = []
    for _ in range(ticks):
        results.extend(runner.tick(now))
        now += timedelta(seconds=step)
    return results


def test_autonomous_entry_partial_and_full_exit_are_synthetic(tmp_path: Path) -> None:
    responses = [
        _obs(observed_at=0, price_usd="1"),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, price_usd="2.0"),
        _obs(observed_at=4, price_usd="0.9"),
    ]
    path, runner = _campaign(tmp_path, responses)
    _advance(runner, 5)
    status = runner.status()
    assert status["orders"] == 3
    assert status["open_positions"] == 0
    assert status["result_class"] == "SYNTHETIC"
    assert status["orders_enabled"] is False
    invariant = accounting_invariant(path)
    assert invariant["cash_matches_fills"] is True
    assert invariant["duplicate_orders"] == 0
    assert invariant["budgets_within_cap"] is True
    runner.close()


def test_trailing_exit_and_liquidity_failure_do_not_invent_cash(tmp_path: Path) -> None:
    responses = [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, price_usd="2.2"),
        _obs(observed_at=4, price_usd="1.9"),
    ]
    path, runner = _campaign(tmp_path, responses)
    _advance(runner, 5)
    assert accounting_invariant(path)["cash_matches_fills"] is True
    runner.close()
    collapse = [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, reserve_usd="0"),
    ]
    path = tmp_path / "collapse.db"
    initialize_campaign(path, now=START, budgets={"gecko": 400, "solana_rpc": 20, "news_rss": 4})
    runner = ProspectiveRunner(path, ScriptedProvider(collapse))
    _advance(runner, 4)
    status = runner.status()
    assert status["open_positions"] == 1
    assert "MintA" in "".join(status["unresolved_open_positions"]) or status["unresolved_open_positions"]
    assert accounting_invariant(path)["cash_matches_fills"] is True
    runner.close()


def test_security_blocks_apply_to_every_profile_and_ignore_score() -> None:
    concentrated = _obs(accounts=[{"token_account": "big", "owner": "whale", "owner_verified": False, "share": "0.60", "amount": "60"}], opportunity_score=100)
    unknown = _obs(accounts=[{"token_account": "big", "owner": "whale", "owner_verified": False, "share": "0.25", "amount": "25"}])
    for profile in ("conservative", "balanced", "aggressive"):
        blocked = assess_observation([concentrated], concentrated, profile, "mock")
        unresolved = assess_observation([unknown], unknown, profile, "mock")
        assert blocked["entry_allowed"] is False
        assert blocked["security_decision"] in {"BLOCK_ENTRY", "REJECT_TOKEN"}
        assert blocked["opportunity_overrode_security"] is False
        assert unresolved["entry_allowed"] is False
        assert unresolved["security_decision"] == "BLOCK_ENTRY"


def test_security_deterioration_after_entry_attempts_exit(tmp_path: Path) -> None:
    responses = [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, price_usd="1.3", mint_authority="VERIFIED_PRESENT"),
    ]
    path, runner = _campaign(tmp_path, responses)
    _advance(runner, 4)
    assert runner.status()["orders"] == 2
    assert runner.status()["open_positions"] == 0
    assert accounting_invariant(path)["cash_matches_fills"] is True
    runner.close()


def test_low_disk_blocks_new_entries(tmp_path: Path) -> None:
    path, runner = _campaign(
        tmp_path,
        [_obs(observed_at=0), _obs(observed_at=1, price_usd="1"), _obs(observed_at=2, price_usd="1.25")],
        disk_free=0,
    )
    _advance(runner, 3)
    assert runner.status()["orders"] == 0
    assert runner.status()["emergency_stop"] is True
    runner.close()


def test_missing_liquidity_unknown_costs_and_budget_block_entry(tmp_path: Path) -> None:
    missing = assess_observation([_obs(reserve_usd=None)], _obs(reserve_usd=None), "balanced", "mock")
    costly = assess_observation([_obs(costs_known=False)], _obs(costs_known=False), "balanced", "mock")
    assert missing["entry_allowed"] is False
    assert costly["entry_allowed"] is False
    responses = [_obs(observed_at=0), _obs(observed_at=1, price_usd="1"), _obs(observed_at=2, price_usd="1.25")]
    path, runner = _campaign(tmp_path, responses, budgets={"gecko": 2, "solana_rpc": 5, "news_rss": 0})
    _advance(runner, 3)
    assert runner.status()["orders"] == 0
    runner.close()


def test_provider_failure_is_not_retried_and_duplicates_do_not_double_fill(tmp_path: Path) -> None:
    path = tmp_path / "fail.db"
    initialize_campaign(path, now=START, budgets={"gecko": 3, "solana_rpc": 3, "news_rss": 0})
    runner = ProspectiveRunner(path, ScriptedProvider([_obs()], fail_indexes={0}))
    runner.tick(START)
    assert runner.status()["orders"] == 0
    budgets = runner.status()["budgets"]["gecko"]
    assert budgets["consumed"] == 1
    runner.tick(START + timedelta(seconds=300))
    assert runner.status()["budgets"]["gecko"]["consumed"] == 1
    runner.close()
    responses = [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=2, price_usd="1.25"),
    ]
    path, runner = _campaign(tmp_path / "dup", responses)
    _advance(runner, 4)
    assert runner.status()["orders"] == 1
    assert accounting_invariant(path)["cash_matches_fills"] is True
    runner.close()


def test_crash_restart_and_second_worker(tmp_path: Path) -> None:
    responses = [_obs(observed_at=0), _obs(observed_at=1, price_usd="1"), _obs(observed_at=2, price_usd="1.25"), _obs(observed_at=3, price_usd="1.3")]
    path, runner = _campaign(tmp_path, responses)
    runner.tick(START)
    runner.fault = "before_commit"
    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        runner.tick(START + timedelta(seconds=300))
    assert runner.status()["orders"] == 0
    runner.fault = None
    runner.tick(START + timedelta(seconds=300))
    assert runner.status()["orders"] == 1
    cash = runner.status()["virtual_cash"]
    runner.close()
    resumed = ProspectiveRunner(path, ScriptedProvider([_obs(observed_at=4, price_usd="1.3")]), token="recovery", stale_seconds=30)
    resumed.tick(START + timedelta(seconds=400))
    assert resumed.status()["orders"] == 1
    assert resumed.status()["open_positions"] == 1
    assert resumed.status()["virtual_cash"] == cash
    blocked = ProspectiveRunner(path, ScriptedProvider([_obs()]), token="other", stale_seconds=30)
    with pytest.raises(RuntimeError, match="WORKER_LOCK_HELD"):
        blocked.tick(START + timedelta(seconds=400))
    resumed.close()
    blocked.close()


def test_emergency_stop_expiry_and_zero_trades(tmp_path: Path) -> None:
    path, runner = _campaign(tmp_path, [_obs(observed_at=0), _obs(observed_at=1), _obs(observed_at=2, price_usd="1.25")])
    runner.emergency_stop(START, "operator")
    _advance(runner, 3)
    status = runner.status()
    assert status["orders"] == 0
    assert status["emergency_stop"] is True
    assert status["stop_liquidates_positions"] is False
    runner.close()
    quiet = [_obs(observed_at=index, reserve_usd="50", price_usd="1") for index in range(4)]
    path, runner = _campaign(tmp_path / "quiet", quiet)
    _advance(runner, 4)
    assert runner.status()["orders"] == 0
    runner.close()
    path = tmp_path / "expired.db"
    initialize_campaign(path, now=START, duration_seconds=1)
    runner = ProspectiveRunner(path, ScriptedProvider([_obs(observed_at=0), _obs(observed_at=1), _obs(observed_at=2, price_usd="1.25")]))
    runner.tick(START)
    runner.tick(START + timedelta(seconds=300))
    assert runner.status()["agent_state"] == "EXPIRED"
    assert runner.status()["orders"] == 0
    runner.close()


def test_same_symbol_is_not_the_same_token_and_rate_limit_holds(tmp_path: Path) -> None:
    first = _obs(observed_at=0)
    second = _obs(mint=MINT_B, pool=POOL_B, symbol="alpha", observed_at=0)
    path = tmp_path / "symbols.db"
    initialize_campaign(path, now=START, spacing_seconds=100)
    runner = ProspectiveRunner(path, ScriptedProvider([first, second]))
    runner.tick(START)
    rows = runner.connection.execute("SELECT mint, symbol FROM candidates").fetchall()
    assert {row["mint"] for row in rows} == {MINT}
    runner.connection.execute(
        "INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool) VALUES ('discover-spacing', 'discover', 'gecko', 40, ?, 'SCHEDULED', NULL, NULL, NULL)",
        ((START + timedelta(seconds=50)).isoformat(),),
    )
    runner.connection.commit()
    runner.tick(START + timedelta(seconds=50))
    pending = runner.connection.execute("SELECT status FROM jobs WHERE job_key = 'discover-spacing'").fetchone()["status"]
    assert pending == "SCHEDULED"
    runner.close()


def test_pending_manifests_and_revised_stage49b_stay_unauthorized(tmp_path: Path) -> None:
    plan = pending_evidence_plan()
    assert plan["combined_maximum"] == 8
    assert plan["combined_consumed"] == 0
    assert plan["dispatched"] is False
    assert plan["owner_followup"]["hash_matches_expected"] is True
    assert plan["owner_followup"]["target"] == "FhVo3mqL8PW5pH5U2CN4XE33DokiyZnUwuGpH2hmHLuM"
    assert plan["owner_followup"]["method"] == "getAccountInfo"
    assert plan["execution_cost"]["hash_matches_expected"] is True
    assert plan["execution_cost"]["max_requests"] == 7
    with pytest.raises(RuntimeError, match="EVIDENCE_NOT_AUTHORIZED"):
        dispatch_pending_evidence()
    revised = revised_stage49b_manifest()
    assert revised["activated"] is False
    assert revised["budgets_increased"] is False
    assert revised["duration_increased"] is False
    assert revised["budgets"]["combined"] == 50
    assert revised["safe_support"]["open_positions"] == 1
    assert revised["supersedes_sha256"] == "22968f1b83536309453cb9a16a51c9f99c6ba00903a2e570bb29a093694135bf"
    assert stage49b_proposal()["manifest_sha256"] == revised["supersedes_sha256"]
    assert stage49b_proposal()["activated"] is False
    with pytest.raises(RuntimeError, match="PILOT_NOT_ACTIVATED"):
        dispatch_stage49b()
    with pytest.raises(RuntimeError, match="GENUINE_PROVIDER_NOT_AUTHORIZED"):
        GenuineProvider().fetch({})
    with pytest.raises(RuntimeError, match="PRODUCTION_PORTFOLIO_PROTECTED"):
        initialize_campaign(tmp_path / "meme_hunter.db", now=START)
    observation = current_ownership_observation()
    assert observation["current_security_decision"] == "BLOCK_ENTRY"
    assert campaign_proposal is not None
    assert default_database().name == "prospective.db"


def test_closed_book_reconciles_entry_cost_outside_realized_pnl(tmp_path: Path) -> None:
    responses = [
        _obs(observed_at=0, price_usd="1"),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, price_usd="2.0"),
        _obs(observed_at=4, price_usd="0.9"),
    ]
    path, runner = _campaign(tmp_path, responses)
    _advance(runner, 5)
    report = reconcile_portfolio(path)
    runner.close()
    assert report["starting_cash"] == "100.00000000"
    assert report["ending_cash"] == "100.60308800"
    assert report["cash_change"] == "0.60308800"
    assert report["gross_trading_pnl"] == "0.80000000"
    assert report["net_realized_pnl"] == "0.67483800"
    assert report["entry_costs"] == "0.07175000"
    assert report["exit_costs"] == "0.12516200"
    assert report["execution_costs"] == "0.19691200"
    assert report["failed_attempt_costs"] == "0.00000000"
    assert report["recoverable_rent"] == "0.00000000"
    assert report["reserved_cash"] == "0"
    assert report["open_positions"] == 0
    assert report["closed_book_reconciles"] is True
    assert report["difference_explained_by_entry_cost"] is True
    position = None
    connection_check = path
    assert connection_check.is_file()


def test_partial_exit_splits_cost_basis_and_failed_exit_debits_once(tmp_path: Path) -> None:
    responses = [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, price_usd="2.0"),
    ]
    path, runner = _campaign(tmp_path, responses)
    _advance(runner, 4)
    position = runner.connection.execute("SELECT quantity, cost_basis, partial_taken, status FROM positions").fetchone()
    assert position["partial_taken"] == 1
    assert position["status"] == "OPEN"
    assert position["cost_basis"] == "2.50000000"
    assert position["quantity"] == "2.00000000"
    runner.close()
    failed = [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, reserve_usd="0"),
        _obs(observed_at=4, reserve_usd="0"),
    ]
    path = tmp_path / "failed.db"
    initialize_campaign(path, now=START, budgets={"gecko": 400, "solana_rpc": 20, "news_rss": 4})
    runner = ProspectiveRunner(path, ScriptedProvider(failed))
    _advance(runner, 5)
    assert runner.status()["open_positions"] == 1
    report = reconcile_portfolio(path)
    assert report["failed_attempt_costs"] == "0.05050000"
    assert report["closed_book_reconciles"] is False
    assert accounting_invariant(path)["cash_matches_fills"] is True
    assert runner.connection.execute("SELECT COUNT(*) AS n FROM cash_adjustments").fetchone()["n"] == 1
    runner.close()


def test_request_crashes_do_not_refund_dispatched_calls_or_double_fill(tmp_path: Path) -> None:
    path = tmp_path / "before-dispatch.db"
    initialize_campaign(path, now=START, budgets={"gecko": 400, "solana_rpc": 20, "news_rss": 4})
    runner = ProspectiveRunner(path, ScriptedProvider([_obs(observed_at=0)]), fault="before_dispatch")
    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        runner.tick(START)
    assert runner.status()["budgets"]["gecko"]["consumed"] == 0
    assert runner.status()["budgets"]["gecko"]["reserved"] == 1
    runner.fault = None
    runner.tick(START + timedelta(seconds=1))
    assert runner.status()["budgets"]["gecko"]["reserved"] == 0
    assert runner.status()["budgets"]["gecko"]["consumed"] == 1
    runner.close()

    path = tmp_path / "after-dispatch.db"
    calls = {"count": 0}

    class Counting:
        def fetch(self, _job):
            calls["count"] += 1
            if calls["count"] == 1:
                return _obs(observed_at=0)
            raise RuntimeError("RETRY_FORBIDDEN")

    initialize_campaign(path, now=START, budgets={"gecko": 400, "solana_rpc": 20, "news_rss": 4})
    runner = ProspectiveRunner(path, Counting(), fault="after_dispatch")
    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        runner.tick(START)
    consumed = runner.status()["budgets"]["gecko"]["consumed"]
    assert consumed == 1
    runner.fault = None
    runner.tick(START + timedelta(seconds=1))
    assert runner.status()["budgets"]["gecko"]["consumed"] == consumed
    assert calls["count"] == 1
    unresolved = runner.connection.execute("SELECT status FROM jobs WHERE dispatch_state = 'DISPATCHED'").fetchone()
    assert unresolved["status"] == "UNRESOLVED"
    runner.close()

    path = tmp_path / "before-response.db"
    initialize_campaign(path, now=START, budgets={"gecko": 400, "solana_rpc": 20, "news_rss": 4})
    runner = ProspectiveRunner(path, ScriptedProvider([_obs(observed_at=0)]), fault="before_response")
    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        runner.tick(START)
    assert runner.status()["budgets"]["gecko"]["consumed"] == 1
    assert runner.connection.execute("SELECT response_json FROM jobs").fetchone()["response_json"] is None
    runner.fault = None
    runner.tick(START + timedelta(seconds=1))
    assert runner.connection.execute("SELECT COUNT(*) AS n FROM provider_calls WHERE job_key = 'discover-0'").fetchone()["n"] == 1
    runner.close()


def test_stale_worker_cannot_write_after_takeover(tmp_path: Path) -> None:
    path, runner = _campaign(tmp_path, [_obs(observed_at=0)])
    runner.tick(START)
    replacement = ProspectiveRunner(path, ScriptedProvider([_obs(observed_at=1)]), token="replacement", stale_seconds=30)
    replacement.tick(START + timedelta(seconds=100))
    with pytest.raises(RuntimeError, match="STALE_WORKER"):
        runner.tick(START + timedelta(seconds=200))
    runner.close()
    replacement.close()


def test_long_hold_budget_refuses_entry_and_expiry_does_not_invent_an_exit(tmp_path: Path) -> None:
    requirement = monitoring_requirement(7200, 7200)
    assert requirement["gecko"] == 242
    assert requirement["rpc"] == 3
    path, runner = _campaign(
        tmp_path,
        [_obs(observed_at=0), _obs(observed_at=1, price_usd="1"), _obs(observed_at=2, price_usd="1.25")],
        budgets={"gecko": 26, "solana_rpc": 20, "news_rss": 4},
    )
    _advance(runner, 4)
    assert runner.status()["orders"] == 0
    runner.close()
    path = tmp_path / "open-expiry.db"
    initialize_campaign(path, now=START, duration_seconds=7200, budgets={"gecko": 400, "solana_rpc": 20, "news_rss": 4})
    runner = ProspectiveRunner(path, ScriptedProvider([
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
    ]))
    runner.tick(START)
    runner.tick(START + timedelta(seconds=300))
    assert runner.status()["open_positions"] == 1
    runner.tick(START + timedelta(seconds=7200))
    assert runner.status()["agent_state"] == "EXPIRED"
    assert runner.status()["open_positions"] == 1
    assert runner.status()["orders"] == 1
    runner.close()


def test_discovery_cannot_spend_open_position_reserve(tmp_path: Path) -> None:
    path, runner = _campaign(tmp_path, [
        _obs(observed_at=0),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
    ])
    _advance(runner, 3)
    assert runner.status()["open_positions"] == 1
    gecko = runner.status()["budgets"]["gecko"]
    assert gecko["monitoring_reserved"] > 0
    runner.connection.execute(
        "INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool) VALUES ('discover-late', 'discover', 'gecko', 40, ?, 'SCHEDULED', NULL, NULL, NULL)",
        ((START + timedelta(seconds=700)).isoformat(),),
    )
    runner.connection.execute(
        "UPDATE budgets SET consumed = maximum - monitoring_reserved WHERE provider = 'gecko'"
    )
    runner.connection.commit()
    runner.tick(START + timedelta(seconds=700))
    status = runner.connection.execute("SELECT status FROM jobs WHERE job_key = 'discover-late'").fetchone()["status"]
    assert status == "SCHEDULED"
    assert runner.status()["open_positions"] == 1
    runner.close()


def test_genuine_adapter_uses_mock_transport_and_not_synthetic_costs() -> None:
    with pytest.raises(RuntimeError, match="GENUINE_PROVIDER_NOT_AUTHORIZED"):
        GenuineProvider().fetch({"kind": "discover"})
    calls = []

    def transport(spec):
        calls.append(spec)
        return {"status": 200, "body": {"mint": MINT, "pool": POOL, "price_usd": "1", "reserve_usd": "20000"}}

    provider = GenuineProvider(
        manifest={
            "mode": "PAPER_ONLY",
            "authorized": True,
            "orders_enabled": False,
            "wallet_connected": False,
            "requests": [{"kind": "discover", "method": "GET", "endpoint": "https://api.geckoterminal.com/api/v2/networks/solana/new_pools"}],
        },
        transport=transport,
    )
    payload = provider.fetch({"kind": "discover"})
    assert calls and calls[0]["follow_redirects"] is False
    assert payload["result_class"] == "GENUINE_DATA_PAPER"
    assert payload["synthetic_cost_model_used"] is False
    assert payload["costs_known"] is False
    assert payload["orders_enabled"] is False


def test_evidence_authorization_reserves_before_send_and_cli_does_not_send(tmp_path: Path) -> None:
    owner = validate_manifest("stage49a3-owner-account-preview")
    cost = validate_manifest("stage49a3-execution-cost-preview")
    assert owner["manifest_sha256"] == "bfa4a01e7a52166556cefcc6124ba696993bad4c275ee4b004716c417f0d99e1"
    assert cost["manifest_sha256"] == "dc0544d30433c0584849b51ed0bffc984643c604902f6951b0afdba23d822bfd"
    ledger = tmp_path / "ledger.json"
    with pytest.raises(RuntimeError, match="EVIDENCE_NOT_AUTHORIZED"):
        authorize_evidence("stage49a3-owner-account-preview", "nope", ledger)
    record = authorize_evidence("stage49a3-owner-account-preview", EVIDENCE_AUTHORIZATION_PHRASE, ledger)
    assert record["consumed"] == 0
    with pytest.raises(RuntimeError, match="EVIDENCE_EXECUTION_NOT_CONFIRMED"):
        execute_evidence("stage49a3-owner-account-preview", EVIDENCE_AUTHORIZATION_PHRASE, ledger, lambda _spec: {}, confirm_send=False)
    sent = []

    def transport(spec):
        sent.append(spec["endpoint"])
        return {"status": 200, "body": {"api-key": "hidden", "note": "api-key=secret-value"}}

    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        execute_evidence(
            "stage49a3-owner-account-preview",
            EVIDENCE_AUTHORIZATION_PHRASE,
            ledger,
            transport,
            confirm_send=True,
            fault="before_dispatch",
        )
    assert sent == []
    release_unsent_reservation("stage49a3-owner-account-preview", ledger)
    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        execute_evidence(
            "stage49a3-owner-account-preview",
            EVIDENCE_AUTHORIZATION_PHRASE,
            ledger,
            transport,
            confirm_send=True,
            fault="after_dispatch",
        )
    assert sent == []
    stored = json.loads(ledger.read_text(encoding="utf-8"))
    assert stored["campaigns"]["stage49a3-owner-account-preview"]["consumed"] == 1
    review = sol_usd_evidence_requirements()
    assert review["sol_usd_from_existing_requests"] == "NOT_ESTABLISHED"
    assert review["manifest_modified"] is False
    assert review["real_transaction_required"] is False
    capacity = stage49b_capacity_review()
    assert capacity["reviewed_sha256"] == revised_stage49b_manifest()["manifest_sha256"]
    assert capacity["current_budget_supports_one_full_hold"] is False
    assert capacity["budgets_increased"] is False
    assert capacity["activated"] is False
