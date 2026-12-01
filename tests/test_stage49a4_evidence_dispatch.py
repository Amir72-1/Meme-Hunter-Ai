import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.pumpswap_feeconfig_layout import (
    PUMP_FEE_PROGRAM_ID,
    encode_fee_config,
    pump_amm_fee_config_pda,
    pump_bonding_fee_config_pda,
)
from app.services.pumpswap_sdk_reference import SdkFeeTier, SdkFees, WSOL_MINT
from app.services.stage47_worker import GECKO_MULTI, SOLANA_RPC
from app.services.stage49a4_evidence import (
    evidence_request_permitted,
    execute_evidence,
    validate_manifest,
)
from app.services.stage49a4_runner import (
    EVIDENCE_AUTHORIZATION_PHRASE,
    ProspectiveRunner,
    ScriptedProvider,
    accounting_invariant,
    dispatch_pending_evidence,
    dispatch_stage49b,
    gecko_request_ceiling_source,
    initialize_campaign,
    preliminary_stage49b_manifest,
    revised_stage49b_manifest,
)
from app.services.stage49_paper import (
    FREG_POOL,
    current_ownership_observation,
    evidence_paper_cost,
    execution_cost_manifest,
    ownership_followup_manifest,
    sol_usd_manifest,
)
from tools.stage49a4_evidence import main

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
MINT = "EvidenceMint1111111111111111111111111111111"


def _fee_account() -> dict:
    raw = encode_fee_config(
        admin=PUMP_FEE_PROGRAM_ID,
        flat_fees=SdkFees(30, 5, 5),
        fee_tiers=[SdkFeeTier(0, SdkFees(30, 5, 5))],
    )
    return {
        "data": [base64.b64encode(raw).decode("ascii"), "base64"],
        "owner": PUMP_FEE_PROGRAM_ID,
        "executable": False,
        "lamports": 1,
    }


def _rpc(result) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "result": result}


def _row(*, method: str, endpoint: str, rpc_method: str | None, params, body: dict) -> dict:
    return {
        "provider": "solana_rpc" if method == "POST" else "gecko",
        "method": method,
        "endpoint": endpoint,
        "rpc_method": rpc_method,
        "params": params,
        "response": {"status": 200, "body": body},
    }


def _complete_records(*, priority: int = 0, include_sol: bool = True) -> list[dict]:
    observation = current_ownership_observation()
    amm, _bump = pump_amm_fee_config_pda()
    bonding, _bonding_bump = pump_bonding_fee_config_pda()
    rows = [
        _row(method="POST", endpoint=SOLANA_RPC, rpc_method="getAccountInfo", params=[amm, {"encoding": "base64"}], body=_rpc({"value": _fee_account()})),
        _row(method="POST", endpoint=SOLANA_RPC, rpc_method="getAccountInfo", params=[bonding, {"encoding": "base64"}], body=_rpc({"value": None})),
        _row(
            method="POST",
            endpoint=SOLANA_RPC,
            rpc_method="getTokenAccountBalance",
            params=[observation["prefix_decoded_base_vault"]],
            body=_rpc({"value": {"amount": "1000", "decimals": 9, "uiAmountString": "0.000001"}}),
        ),
        _row(
            method="POST",
            endpoint=SOLANA_RPC,
            rpc_method="getTokenAccountBalance",
            params=[observation["prefix_decoded_quote_vault"]],
            body=_rpc({"value": {"amount": "2000000000000", "decimals": 9, "uiAmountString": "2000"}}),
        ),
        _row(
            method="POST",
            endpoint=SOLANA_RPC,
            rpc_method="getRecentPrioritizationFees",
            params=[],
            body=_rpc([{"slot": 1, "prioritizationFee": priority}, {"slot": 2, "prioritizationFee": priority}]),
        ),
        _row(method="POST", endpoint=SOLANA_RPC, rpc_method="getMinimumBalanceForRentExemption", params=[165], body=_rpc(2039280)),
        _row(
            method="GET",
            endpoint=GECKO_MULTI + FREG_POOL,
            rpc_method=None,
            params=None,
            body={"data": [{"attributes": {"reserve_in_usd": "20000", "address": FREG_POOL}}]},
        ),
    ]
    if include_sol:
        rows.append(
            _row(
                method="GET",
                endpoint=sol_usd_manifest()["requests"][0]["endpoint"],
                rpc_method=None,
                params=None,
                body={"data": {"attributes": {"token_prices": {WSOL_MINT: "100"}}}},
            )
        )
    return rows


def _obs(**overrides):
    payload = {
        "mint": MINT,
        "pool": FREG_POOL,
        "symbol": "freg",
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
        "evidence_records": _complete_records(),
    }
    payload.update(overrides)
    return payload


def test_manifest_hashes_and_sol_manifest_are_separate() -> None:
    owner = ownership_followup_manifest()
    cost = execution_cost_manifest()
    sol = sol_usd_manifest()
    assert owner["manifest_sha256"] == "bfa4a01e7a52166556cefcc6124ba696993bad4c275ee4b004716c417f0d99e1"
    assert owner["max_requests"] == 1
    assert cost["manifest_sha256"] == "dc0544d30433c0584849b51ed0bffc984643c604902f6951b0afdba23d822bfd"
    assert cost["max_requests"] == 7
    assert sol["manifest_sha256"] == "08a515584bcb3b45e952bdc8b4cf2931d2320a34a2506d06c3e36fe912a5724f"
    assert sol["max_requests"] == 1
    assert sol["activated"] is False
    assert sol["separate_from_execution_cost_manifest"] == cost["manifest_sha256"]
    assert validate_manifest(sol["campaign_id"])["requests"][0]["endpoint"].endswith(WSOL_MINT)


def test_mock_dispatch_requires_authorization_and_does_not_repeat(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.json"
    calls = []

    def transport(spec):
        calls.append(spec)
        assert spec["follow_redirects"] is False
        assert spec["retries"] == 0
        return {"status": 200, "body": {"ok": True, "api-key": "hidden"}}

    with pytest.raises(RuntimeError, match="EVIDENCE_NOT_AUTHORIZED"):
        dispatch_pending_evidence()
    with pytest.raises(RuntimeError, match="EVIDENCE_NOT_AUTHORIZED"):
        dispatch_pending_evidence(phrase="nope", campaign_id="stage49a3-owner-account-preview", confirm_send=True, transport=transport, ledger_path=ledger)
    with pytest.raises(SystemExit, match="EVIDENCE_EXECUTION_NOT_CONFIRMED"):
        main(
            ["--campaign", "stage49a3-owner-account-preview", "--execute", "--phrase", EVIDENCE_AUTHORIZATION_PHRASE, "--ledger", str(ledger)],
            transport=transport,
        )
    assert calls == []
    main(
        ["--campaign", "stage49a3-owner-account-preview", "--authorize", "--phrase", EVIDENCE_AUTHORIZATION_PHRASE, "--ledger", str(ledger)],
        transport=transport,
    )
    first = execute_evidence(
        "stage49a3-owner-account-preview",
        EVIDENCE_AUTHORIZATION_PHRASE,
        ledger,
        transport,
        confirm_send=True,
        now=START,
    )
    assert first["status"] == "CONSUMED"
    assert first["consumed"] == 1
    assert len(calls) == 1
    assert calls[0]["rpc_method"] == "getAccountInfo"
    assert calls[0]["endpoint"] == SOLANA_RPC
    stored = json.loads(ledger.read_text(encoding="utf-8"))
    row = stored["campaigns"]["stage49a3-owner-account-preview"]["requests"][0]
    assert row["state"] == "CONSUMED"
    assert row["response"]["body"]["api-key"] == "[REDACTED]"
    with pytest.raises(RuntimeError, match="EVIDENCE_BUDGET_EXHAUSTED"):
        execute_evidence(
            "stage49a3-owner-account-preview",
            EVIDENCE_AUTHORIZATION_PHRASE,
            ledger,
            transport,
            confirm_send=True,
            now=START + timedelta(seconds=5),
        )
    assert len(calls) == 1


def test_cost_and_sol_manifests_execute_once_each_through_mock_transport(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.json"
    calls = []

    def transport(spec):
        calls.append((spec["method"], spec["endpoint"], spec.get("rpc_method")))
        return {"status": 200, "body": {"jsonrpc": "2.0", "id": 1, "result": None}}

    for campaign, count in (("stage49a3-execution-cost-preview", 7), ("stage49a4-sol-usd-preview", 1)):
        main(["--campaign", campaign, "--authorize", "--phrase", EVIDENCE_AUTHORIZATION_PHRASE, "--ledger", str(ledger)])
        for index in range(count):
            result = execute_evidence(
                campaign,
                EVIDENCE_AUTHORIZATION_PHRASE,
                ledger,
                transport,
                confirm_send=True,
                now=START + timedelta(seconds=index * 2),
            )
            assert result["status"] == "CONSUMED"
        with pytest.raises(RuntimeError, match="EVIDENCE_BUDGET_EXHAUSTED"):
            execute_evidence(campaign, EVIDENCE_AUTHORIZATION_PHRASE, ledger, transport, confirm_send=True, now=START + timedelta(hours=1))
    assert len(calls) == 8
    assert ("GET", sol_usd_manifest()["requests"][0]["endpoint"], None) in calls
    assert all(item[2] != "sendTransaction" for item in calls)


def test_endpoint_guard_rejects_transactions_and_unknown_hosts() -> None:
    assert evidence_request_permitted(
        {"provider": "solana_rpc", "method": "POST", "endpoint": SOLANA_RPC, "rpc_method": "getAccountInfo", "params": ["abc", {"encoding": "base64"}], "follow_redirects": False}
    )
    assert evidence_request_permitted({"provider": "solana_rpc", "method": "POST", "endpoint": SOLANA_RPC, "rpc_method": "sendTransaction", "params": [], "follow_redirects": False}) is False
    assert evidence_request_permitted({"provider": "gecko", "method": "GET", "endpoint": "https://example.invalid/price", "rpc_method": None, "follow_redirects": False}) is False
    assert evidence_request_permitted({"provider": "solana_rpc", "method": "POST", "endpoint": "https://mainnet.helius-rpc.com", "rpc_method": "getAccountInfo", "params": [], "follow_redirects": False}) is False


def test_missing_evidence_blocks_and_complete_zero_priority_evidence_prices_a_paper_entry() -> None:
    missing = evidence_paper_cost([], pool=FREG_POOL, size=5, reserve_usd="20000")
    assert missing["entry_supported"] is False
    assert missing["permanent_cost_usd"] == "UNKNOWN"
    assert "sol_usd" in missing["missing_critical"]
    assert missing["synthetic_cost_model_used"] is False
    positive = evidence_paper_cost(_complete_records(priority=50), pool=FREG_POOL, size=5, reserve_usd="20000")
    assert positive["entry_supported"] is False
    assert "priority_fee_usd" in positive["missing_critical"]
    assert positive["priority_fee_source"] == "POSITIVE_SAMPLE_WITHOUT_SINGLE_POOL_COMPUTE_LIMIT"
    assert positive["compute_unit_limit"] == "NOT_ESTABLISHED"
    assert positive["priority_fee_is_incurred_transaction_fee"] is False
    assert positive["rent_counted_as_permanent_cost"] is False
    other_pool = evidence_paper_cost(_complete_records(), pool="not-the-freg-pool", size=5, reserve_usd="20000")
    assert other_pool["entry_supported"] is False
    assert "pool_specific_evidence" in other_pool["missing_critical"]
    ready = evidence_paper_cost(_complete_records(), pool=FREG_POOL, size=5, reserve_usd="20000")
    assert ready["entry_supported"] is False
    assert ready["permanent_cost_usd"] == "UNKNOWN"
    assert ready["sensitivity_permanent_cost_usd"] == "0.02175"
    assert ready["liquidity"]["classification"] == "UNVERIFIED_VAULT_IDENTITY"
    assert ready["liquidity"]["rug_pull"] is False
    assert ready["liquidity"]["used_for_unrelated_candidates"] is False
    assert ready["priority_fee_source"] == "ZERO_RATE_SENSITIVITY_ESTIMATE"
    assert ready["priority_fee_guarantees_future_samples"] is False
    assert ready["priority_fee_is_incurred_transaction_fee"] is False
    assert ready["rent_counted_as_permanent_cost"] is False
    assert ready["result_class"] == "GENUINE_DATA_PAPER"
    assert ready["verified_execution"] is False
    assert ready["orders_enabled"] is False
    without_sol = evidence_paper_cost(_complete_records(include_sol=False), pool=FREG_POOL, size=5, reserve_usd="20000")
    assert without_sol["entry_supported"] is False


def test_genuine_runner_uses_evidence_cost_and_blocks_when_sol_usd_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "prospective.db"
    initialize_campaign(path, now=START, provider_mode="genuine", spacing_seconds=0, budgets={"gecko": 400, "solana_rpc": 40, "news_rss": 4})
    responses = [
        _obs(observed_at=0, price_usd="1"),
        _obs(observed_at=1, price_usd="1"),
        _obs(observed_at=2, price_usd="1.25"),
        _obs(observed_at=3, price_usd="2.0"),
        _obs(observed_at=4, price_usd="0.9"),
    ]
    runner = ProspectiveRunner(path, ScriptedProvider(responses))
    now = START
    for _ in range(5):
        runner.tick(now)
        now += timedelta(seconds=300)
    assert runner.status()["orders"] == 0
    assert runner.status()["orders_enabled"] is False
    assert runner.status()["execution_ready"] is False
    assert accounting_invariant(path)["cash_matches_fills"] is True
    runner.close()

    blocked = tmp_path / "blocked.db"
    initialize_campaign(blocked, now=START, provider_mode="genuine", spacing_seconds=0, budgets={"gecko": 400, "solana_rpc": 40, "news_rss": 4})
    blocked_runner = ProspectiveRunner(blocked, ScriptedProvider([_obs(evidence_records=_complete_records(include_sol=False), observed_at=index) for index in range(5)]))
    now = START
    for _ in range(5):
        blocked_runner.tick(now)
        now += timedelta(seconds=300)
    assert blocked_runner.status()["orders"] == 0
    blocked_runner.close()


def test_preliminary_stage49b_keeps_sol_refresh_outside_the_ceiling() -> None:
    ceiling = gecko_request_ceiling_source()
    assert ceiling["value"] == 150
    assert ceiling["source_file"] == "app/services/stage47_continuous_agent.py"
    assert ceiling["source_line"] == 41
    assert ceiling["classification"] == "INTERNAL_CAMPAIGN_RESTRICTION"
    assert ceiling["provider_documented_limit"] == "UNKNOWN"
    assert ceiling["constant_changed"] is False
    proposal = preliminary_stage49b_manifest()
    assert proposal["activated"] is False
    assert proposal["budgets_applied"] is False
    assert proposal["budgets"] == {"gecko": 254, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 287}
    assert proposal["sol_usd_refresh"]["added_to_ceiling"] is False
    assert proposal["sol_usd_refresh"]["unfunded_gecko_requests"] == 4
    assert proposal["rpc_composition"]["total"] == 29
    assert proposal["runner_budgets_changed"] is False
    assert revised_stage49b_manifest()["budgets"]["combined"] == 50
    with pytest.raises(RuntimeError, match="PILOT_NOT_ACTIVATED"):
        dispatch_stage49b()
