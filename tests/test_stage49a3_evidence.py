from app.services.stage49_paper import (
    campaign_proposal,
    current_ownership_observation,
    discovery_interval_comparison,
    execution_cost_manifest,
    ownership_followup_manifest,
    ownership_manifest,
    runner_readiness,
)


def test_authorized_ownership_read_is_current_and_does_not_rewrite_history() -> None:
    observation = current_ownership_observation()
    assert observation["available"] is True
    assert observation["hash_matched"] is True
    assert observation["manifest_sha256"] == "f6bfd29bf5b9a26c82067e924190e105001cc0e61e77dd793cb802381a96cd7d"
    assert observation["requests_sent"] == 2
    assert observation["retries"] == 0
    assert observation["http_status"] == [200, 200]
    assert observation["current_owner_proves_historical_owner"] is False
    assert observation["historical_files_rewritten"] is False
    assert observation["token_account_equals_prefix_base_vault"] is False
    assert observation["token_account_equals_prefix_quote_vault"] is False
    assert observation["owner_account_was_read"] is False
    assert observation["classification"] == "UNKNOWN_OWNERSHIP"
    assert observation["assumed_developer"] is False
    assert observation["assumed_pool_vault"] is False
    assert observation["current_security_decision"] == "BLOCK_ENTRY"
    assert observation["execution_ready"] is False
    assert observation["layout_fully_accepted"] is False
    assert observation["fee_fields_are_rates"] is False
    assert observation["current_supply_reread"] is False
    assert ownership_manifest()["provider_requests_sent"] == 0
    assert ownership_manifest()["manifest_sha256"] == observation["manifest_sha256"]


def test_followup_and_cost_manifests_stay_unactivated() -> None:
    followup = ownership_followup_manifest()
    cost = execution_cost_manifest()
    assert followup["activated"] is False
    assert followup["max_requests"] == 1
    assert followup["provider_requests_sent"] == 0
    assert followup["current_owner_proves_historical_owner"] is False
    assert cost["activated"] is False
    assert cost["provider_requests_sent"] == 0
    assert cost["max_requests"] == 7
    assert cost["not_in_this_manifest"]["sol_usd_endpoint"] == "NOT_ESTABLISHED"
    assert cost["not_in_this_manifest"]["base_fee_measurement_transaction"] is False
    assert cost["not_in_this_manifest"]["incurred_priority_fee"] == "NOT_MEASURED"
    classes = {item["evidence_class"] for item in cost["requests"]}
    assert "DOCUMENTED_SCHEDULE" in classes
    assert "CURRENT_POOL_OBSERVATION" in classes
    assert "ESTIMATE_NOT_INCURRED" in classes
    priority = next(item for item in cost["requests"] if item["rpc_method"] == "getRecentPrioritizationFees")
    assert "not an incurred" in priority["purpose"]
    again = execution_cost_manifest()
    assert again["manifest_sha256"] == cost["manifest_sha256"]
    assert len(cost["manifest_sha256"]) == 64


def test_discovery_budget_and_runner_are_not_relaxed() -> None:
    rows = {row["interval_seconds"]: row for row in discovery_interval_comparison()["rows"]}
    assert rows[30]["gecko_requests_for_full_window"] == 242
    assert rows[60]["gecko_requests_for_full_window"] == 122
    assert rows[120]["gecko_requests_for_full_window"] == 62
    assert rows[300]["gecko_requests_for_full_window"] == 26
    assert rows[300]["fits_current_gecko_budget"] is True
    assert rows[30]["fits_current_gecko_budget"] is False
    assert discovery_interval_comparison()["executed"] is False
    readiness = runner_readiness()
    assert readiness["hash_matches_expected"] is True
    assert readiness["manifest_sha256"] == "22968f1b83536309453cb9a16a51c9f99c6ba00903a2e570bb29a093694135bf"
    assert readiness["live_runner_exists"] is False
    assert readiness["request_budget_includes_execution_cost_evidence"] is False
    assert readiness["mandatory_security_relaxed"] is False
    assert all(value is False for value in readiness["live_capabilities"].values())
    assert campaign_proposal()["activated"] is False
    assert campaign_proposal()["budgets"]["combined"] == 50
