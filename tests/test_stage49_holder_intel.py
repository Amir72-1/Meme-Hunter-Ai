from decimal import Decimal

from app.services.stage49_holder_intel import (
    FRESHNESS_SECONDS,
    adversarial_scenarios,
    concentration_band,
    freg_holder_gate,
    protect_open_position,
    run_adversarial_suite,
    security_gate,
)


def test_threshold_boundaries_are_unambiguous() -> None:
    assert concentration_band(Decimal("0.0499")) == "LOWER"
    assert concentration_band(Decimal("0.05")) == "CAUTION"
    assert concentration_band(Decimal("0.10")) == "HIGH"
    assert concentration_band(Decimal("0.20")) == "BLOCK_NEW_ENTRY"
    assert concentration_band(Decimal("0.30")) == "CRITICAL_REJECT"
    assert concentration_band(Decimal("0.50")) == "EXTREME_REJECT"


def test_mandatory_blocks_apply_to_every_profile_and_ignore_momentum() -> None:
    report = run_adversarial_suite()
    assert report["label"] == "SYNTHETIC"
    assert report["profiles_agree_on_security"] is True
    assert report["aggressive_bypassed_block"] is False
    assert report["orders_created"] is False
    decisions = {(row["scenario"], row["decision"]) for row in report["results"] if row["profile"] == "aggressive"}
    assert ("individual_60", "REJECT_TOKEN") in decisions
    assert ("individual_95", "REJECT_TOKEN") in decisions
    assert ("unknown_80", "BLOCK_ENTRY") in decisions
    assert ("five_verified_12", "REJECT_TOKEN") in decisions
    assert ("five_funding_source_12", "BLOCK_ENTRY") in decisions
    assert ("high_momentum_concentrated", "REJECT_TOKEN") in decisions
    assert ("distributed_sufficient", "PASS_SECURITY_GATE") in decisions
    assert ("missing_holders", "REQUEST_MORE_EVIDENCE") in decisions
    assert ("stale_security", "REQUEST_MORE_EVIDENCE") in decisions
    assert ("one_wallet_many_accounts", "REJECT_TOKEN") in decisions
    assert ("unsafe_withdraw_authority", "REJECT_TOKEN") in decisions
    assert all(row["opportunity_overrode_security"] is False for row in report["results"])


def test_pool_vault_is_not_removed_without_evidence_and_funding_is_not_proof() -> None:
    pool = security_gate(adversarial_scenarios()["verified_pool_90"], profile="balanced")
    assert pool["holder"]["verified_vault_share"] == "0.90"
    assert pool["holder"]["accounts"][0]["excluded_from_adjusted_concentration"] is True
    assert pool["holder"]["accounts"][0]["assumed_liquidity_pool"] is False
    assert pool["decision"] == "REQUEST_MORE_EVIDENCE"
    funding = security_gate(adversarial_scenarios()["five_funding_source_12"], profile="aggressive")
    assert funding["clusters"]["funding_source_is_not_proof"] is True
    assert funding["clusters"]["downgraded_verified_claims"]
    assert Decimal(funding["clusters"]["suspected_cluster_exposure"]) == Decimal("0.60")
    assert funding["decision"] == "BLOCK_ENTRY"


def test_emergency_exit_preserves_a_position_when_liquidity_is_gone() -> None:
    snapshot = adversarial_scenarios()["liquidity_collapse"]
    protected = protect_open_position({"quantity": "10", "entry": "1", "cost": "10"}, snapshot, profile="balanced")
    assert protected["purchases_frozen"] is True
    assert protected["exit"]["action"] == "EXIT_FAILED"
    assert protected["exit"]["position_preserved"] is True
    assert protected["exit"]["fill_invented"] is False
    assert protected["orders_created"] is False
    sold = protect_open_position({"quantity": "10", "entry": "1", "cost": "10"}, adversarial_scenarios()["developer_selling"], profile="conservative")
    assert sold["gate"]["decision"] == "EMERGENCY_EXIT_REQUIRED"
    assert sold["exit"]["action"] == "SIMULATED_EXIT"
    assert sold["exit"]["verified_fill"] is False
    assert FRESHNESS_SECONDS == 900


def test_stored_freg_account_stays_unknown_and_blocks_without_a_request() -> None:
    review = freg_holder_gate()
    assert review["stored_owner"] == "UNKNOWN"
    assert review["classified_as_developer"] is False
    assert review["classified_as_pool_vault"] is False
    assert review["stage47d_gate"]["largest_role"] == "UNKNOWN_OWNERSHIP"
    assert review["stage47d_gate"]["decision"] == "BLOCK_ENTRY"
    assert review["ownership_manifest_executed"] is False
    assert review["provider_requests_sent"] == 0
    assert review["stage47c_checkpoints"]
    assert all(row["used_stage47d_holders"] is False for row in review["stage47c_checkpoints"])
    assert all(row["decision"] == "REQUEST_MORE_EVIDENCE" for row in review["stage47c_checkpoints"])
