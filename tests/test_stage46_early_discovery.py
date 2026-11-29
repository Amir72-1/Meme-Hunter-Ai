"""Stage 46 offline preflight. No live HTTP and no production writes."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.data_protection import project_live_catalog_path
from app.services.stage43_fresh_discovery import isolated_stage43_dir
from app.services.stage45_wallet_preflight import isolated_stage45_dir
from app.services.stage46_early_discovery import (
    AUTHORIZATION,
    assess_narrative,
    assess_acceleration,
    assess_opportunity,
    classify_listing,
    dispatch_stage46_campaign,
    plan_collection,
    record_forward_outcome,
    research_decision,
    review_stored_stage45,
    review_transaction,
    run_stage46_offline,
    transition,
)


def _tx(fee_payer: str, owner: str) -> dict:
    return {
        "result": {
            "transaction": {
                "signatures": ["sig-review"],
                "message": {
                    "accountKeys": [
                        {"pubkey": fee_payer, "signer": True},
                        {"pubkey": owner, "signer": True},
                    ],
                    "instructions": [],
                    "addressTableLookups": [{"accountKey": "lookup"}],
                },
            },
            "meta": {
                "fee": 5000,
                "preBalances": [10, 10],
                "postBalances": [9, 10],
                "preTokenBalances": [
                    {"owner": owner, "mint": "Mint111111111111111111111111111111111111111", "uiTokenAmount": {"uiAmount": 0}}
                ],
                "postTokenBalances": [
                    {"owner": owner, "mint": "Mint111111111111111111111111111111111111111", "uiTokenAmount": {"uiAmount": 5}}
                ],
            },
        }
    }


def test_fee_payer_is_not_treated_as_the_token_owner() -> None:
    reviewed = review_transaction(_tx("FeePayer11111111111111111111111111111111111", "Owner1111111111111111111111111111111111111"))
    assert reviewed["trade"] is False
    assert reviewed["swap_reconstructed"] is False
    assert reviewed["revised_direction"] == "UNKNOWN"
    assert "fee_payer_is_not_token_owner" in reviewed["reasons"]
    assert reviewed["other_signer_owns_token_accounts"] is True


def test_stored_stage45_transactions_do_not_become_swaps() -> None:
    review = review_stored_stage45()
    assert review["transactions"] == 5
    assert review["verified_reconstructed_swaps"] == 0
    assert review["forced_buy_or_sell"] is False
    assert all(row["trade"] is False for row in review["reviews"])
    assert all(row["original_decoder"].get("direction") == "UNKNOWN" for row in review["reviews"])
    assert any(row["jupiter_router_present"] is True for row in review["reviews"])
    assert all(row["jupiter_instruction_layout"] == "UNSUPPORTED" for row in review["reviews"])


def test_listing_boost_and_narrative_are_not_creation_or_affiliation() -> None:
    listing = classify_listing({"profiled_at": "2026-11-26T00:00:00+00:00", "boosted": True})
    assert listing["kind"] == "PROMOTED_OR_RECENTLY_LISTED"
    assert listing["genuinely_new"] is False
    narrative = assess_narrative(
        {
            "category": "celebrity_events",
            "name_matches_topic": True,
            "published_at": None,
            "sources": [{"source": "profile", "paid_promotion": True}],
        }
    )
    assert narrative["official_affiliation"] is False
    assert narrative["name_match_is_not_affiliation"] is True
    assert narrative["promotion"] == "PAID"
    assert narrative["publication_time"] == "UNKNOWN"


def test_lifecycle_security_and_acceleration_rules() -> None:
    state = {"status": "NEWLY_DISCOVERED", "history": []}
    state = transition(state, "VALIDATING_IDENTITY", "mint is unverified", "2026-11-26T00:00:01+00:00")
    state = transition(state, "SECURITY_BLOCKED", "mint authority is active", "2026-11-26T00:00:02+00:00")
    with pytest.raises(ValueError):
        transition(state, "QUALIFIED_FOR_RESEARCH", "narrative is popular", "2026-11-26T00:00:03+00:00")
    assert assess_acceleration([{"at": "t1", "value": 1}])["reason"] == "single_snapshot"
    assert assess_acceleration([{"at": "t1", "value": 1}, {"at": "t2", "value": 3}])["increased"] is True
    blocked = assess_opportunity({"security_blocked": True, "narrative_popularity": "high"})
    assert blocked["research_readiness"] == "SECURITY_BLOCKED"
    assert blocked["narrative_can_override_security"] is False


def test_decisions_keep_evidence_and_wait_by_default() -> None:
    evidence = {"missing": ["liquidity"], "security_blocked": False, "qualified": True}
    decision = research_decision(evidence)
    evidence["missing"].append("tampered")
    assert decision["decision"] == "REQUEST_MORE_EVIDENCE"
    assert decision["evidence"]["missing"] == ["liquidity"]
    assert decision["order_placed"] is False
    assert research_decision({"security_blocked": True, "qualified": True})["decision"] == "REJECT"
    assert research_decision({"already_extended": True})["reason"] == "already_extended"
    assert research_decision({})["decision"] == "WAIT"
    with pytest.raises(ValueError, match="lookahead"):
        record_forward_outcome(
            {"decided_at": "2026-11-26T00:10:00+00:00"},
            "5m",
            {"recorded_at": "2026-11-26T00:10:00+00:00"},
        )


def test_planner_rejects_duplicates_stale_rows_and_open_circuits() -> None:
    events = [
        {"provider": "dex", "endpoint": "/profiles"},
        {"provider": "dex", "endpoint": "/profiles"},
        {"provider": "dex", "endpoint": "/stale", "stale": True},
        {"provider": "broken", "endpoint": "/pools"},
    ]
    plan = plan_collection(events, budget=1, seen=set(), failures={"broken": 3})
    assert plan["executed"] is False
    assert plan["scheduling_enabled"] is False
    assert [row["endpoint"] for row in plan["requests"]] == ["/profiles"]
    assert {row["reason"] for row in plan["skipped"]} == {"duplicate", "stale", "circuit_open"}


def test_offline_preflight_preserves_prior_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = project_live_catalog_path()
    before = (catalog.stat().st_mtime_ns, catalog.stat().st_size)
    stage43 = (isolated_stage43_dir() / "request_ledger.json").read_bytes()
    stage45 = (isolated_stage45_dir() / "request_ledger.json").read_bytes()

    def refuse(*_args, **_kwargs):
        raise AssertionError("external request")

    monkeypatch.setattr(httpx.Client, "request", refuse)
    monkeypatch.setattr(httpx.AsyncClient, "request", refuse)
    with pytest.raises(RuntimeError, match="AWAITING_LIVE_AUTHORIZATION"):
        run_stage46_offline(tmp_path, execute_live=True)
    with pytest.raises(RuntimeError, match="AWAITING_LIVE_AUTHORIZATION"):
        dispatch_stage46_campaign(AUTHORIZATION, root=tmp_path)
    report = run_stage46_offline(tmp_path)
    assert report["live_http_executed"] is False
    assert report["verified_reconstructed_swaps"] == 0
    assert report["catalog_unchanged"] is True
    assert report["prior_evidence"]["stage45_attempt_count"] == 6
    assert report["prior_evidence"]["stage43_attempt_count"] == 4
    assert report["prior_evidence"]["stage34_remaining_unspent"] is True
    assert (catalog.stat().st_mtime_ns, catalog.stat().st_size) == before
    assert (isolated_stage43_dir() / "request_ledger.json").read_bytes() == stage43
    assert (isolated_stage45_dir() / "request_ledger.json").read_bytes() == stage45
    ledger = json.loads((tmp_path / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["attempt_count"] == 0
    assert ledger["dispatched"] is False
    manifest = json.loads((tmp_path / "collection_campaign_manifest.json").read_text(encoding="utf-8"))
    assert manifest["executed"] is False
    assert manifest["max_requests"] == 4
    assert manifest["known_cost"] == "UNKNOWN"
    assert (tmp_path / "stage46.db").is_file()
