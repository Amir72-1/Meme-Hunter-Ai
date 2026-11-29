"""Stage 42 offline early-opportunity hunter. No live HTTP."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.data_protection import project_live_catalog_path
from app.services.narrative_engine import TOPIC_CATALOG
from app.services.opportunity_scoring import UNSCORED
from app.services.stage42_opportunity_hunter import (
    CLOCKS,
    ENGINE_KIND,
    HORIZONS,
    OBSERVED_MINTS,
    REQUESTED_MINTS,
    RULE_VERSION,
    STAGE43_CONFIRM,
    classify_candidate,
    discovery_plan,
    isolated_stage42_dir,
    llm_configured,
    mock_candidates,
    mock_narratives,
    proposed_stage43_manifest,
    run_stage42_offline,
    verify_stage41_evidence,
)

NOW = datetime(2026, 11, 24, 20, 0, tzinfo=timezone.utc)


def test_stage41_evidence_preserved() -> None:
    evidence = verify_stage41_evidence()
    assert evidence["requested_count"] == 10
    assert evidence["requested_identities"] == list(REQUESTED_MINTS)
    assert len(evidence["observed_mints"]) == 4
    assert set(evidence["observed_mints"]) == set(OBSERVED_MINTS)
    cov = evidence["coverage"]
    assert cov["tokens_absent"] == 6
    assert cov["market_observation_coverage_pct"] == 40.0
    assert cov["liquidity_coverage_pct"] == 0.0
    assert cov["provider_timestamp_coverage_pct"] == 0.0
    assert cov["classification"] == "INGEST_CLOCK_ONLY"
    assert evidence["matches_required"] is True
    assert evidence["stage41_ledger"]["exhausted"] is True
    assert evidence["stage37"]["present"] is True
    assert evidence["stage38"]["present"] is True
    assert evidence["stage40_liquidity"]["reserve_in_usd"] == 120822.7631
    assert evidence["stage34_remaining_unspent"] is True
    assert evidence["absent_not_classified_dead_or_fraud"] is True
    assert evidence["live_http_repeated"] is False


def test_clocks_not_interchangeable() -> None:
    plan = discovery_plan()
    assert list(plan["clocks_are_not_interchangeable"]) == list(CLOCKS)
    assert plan["executed"] is False
    assert "token_creation_time" in CLOCKS
    assert "mha_discovery_time" in CLOCKS


def test_fresh_versus_stale_and_token_versus_pool_age() -> None:
    narratives = {row["id"]: row for row in mock_narratives(NOW)}
    fresh = mock_candidates(NOW)[0]
    stale = {
        **fresh,
        "mint": "StaleCatalog11111111111111111111111111111",
        "evidence_kind": "GENUINE_PROVIDER",
        "catalog_stale": True,
        "token_age_hours": 300,
        "pool_age_hours": 280,
        "liquidity_usd": "UNKNOWN",
        "volume_acceleration": "UNKNOWN",
        "security": None,
        "provider_timestamp_quality": "INGEST_CLOCK_ONLY",
        "why_discovered": "stale catalog",
    }
    fresh_out = classify_candidate(fresh, narratives.get(fresh["narrative_id"]), NOW)
    stale_out = classify_candidate(stale, None, NOW)
    assert fresh_out["explain"]["derived_features"]["fresh_pool"] is True
    assert stale_out["classification"] == "STALE_DATA"
    assert fresh_out["explain"]["derived_features"]["fresh_token"] is True
    assert stale_out["explain"]["derived_features"]["fresh_token"] is False
    assert stale_out["explain"]["derived_features"]["fresh_pool"] is False
    assert fresh_out["classification"] == "EARLY_MARKET_ACTIVITY"


def test_credible_versus_unverified_narratives() -> None:
    official, rumor = mock_narratives(NOW)
    fresh = mock_candidates(NOW)[0]
    rumor_token = mock_candidates(NOW)[1]
    official_out = classify_candidate(fresh, official, NOW)
    rumor_out = classify_candidate(rumor_token, rumor, NOW)
    assert official["announcement_kind"] == "official_announcement"
    assert rumor["announcement_kind"] == "rumor"
    assert any("narrative" in s for s in official_out["supporting"])
    assert any("rumor" in s for s in rumor_out["contradicting"])
    assert rumor_out["explain"]["model_inferences"]["token_mention_not_official_affiliation"] is True
    assert rumor_out["classification"] == "INSUFFICIENT_DATA"


def test_missing_liquidity_security_wrong_pool_extended() -> None:
    rows = mock_candidates(NOW)
    rumor, extended, blocked, wrong = rows[1], rows[2], rows[3], rows[4]
    narratives = {row["id"]: row for row in mock_narratives(NOW)}
    rumor_out = classify_candidate(rumor, narratives[rumor["narrative_id"]], NOW)
    ext_out = classify_candidate(extended, None, NOW)
    block_out = classify_candidate(blocked, None, NOW)
    wrong_out = classify_candidate(wrong, None, NOW)
    assert "liquidity_usd" in rumor_out["missing"]
    assert rumor_out["classification"] != "EARLY_MARKET_ACTIVITY"
    assert "security" in rumor_out["missing"]
    assert rumor_out["classification"] != "SECURITY_BLOCKED"
    assert wrong_out["classification"] == "INSUFFICIENT_DATA"
    assert "confirmed_pool_identity" in wrong_out["missing"]
    assert ext_out["classification"] == "ALREADY_EXTENDED"
    assert ext_out["explain"]["derived_features"]["prior_extension_evidence"] is True
    assert block_out["classification"] == "SECURITY_BLOCKED"
    low_mcap = {**rumor, "market_cap_usd": 5000, "liquidity_usd": "UNKNOWN"}
    low_out = classify_candidate(low_mcap, None, NOW)
    assert low_out["explain"]["model_inferences"]["low_mcap_is_not_early_opportunity"] is True
    assert low_out["classification"] != "EARLY_MARKET_ACTIVITY"


def test_no_qualifying_exceptional_without_provider_timestamps() -> None:
    fresh = mock_candidates(NOW)[0]
    official = mock_narratives(NOW)[0]
    out = classify_candidate(fresh, official, NOW)
    assert out["exceptional_qualified"] is False
    assert out["exceptional"]["provider_timestamped_observation"] is False


def test_explainable_and_missing_model_configuration() -> None:
    assert llm_configured() is False
    row = mock_candidates(NOW)[0]
    out = classify_candidate(row, mock_narratives(NOW)[0], NOW)
    explain = out["explain"]
    for key in (
        "why_discovered",
        "why_narrative_may_be_relevant",
        "supporting_evidence",
        "contradicting_evidence",
        "missing_critical_fields",
        "security_concerns",
        "additional_observations_required",
        "observed_facts",
        "derived_features",
        "model_inferences",
    ):
        assert key in explain
    assert explain["engine_kind"] == ENGINE_KIND
    assert explain["not_a_trading_signal"] is True


def test_immutable_records_and_no_future_leakage(tmp_path: Path) -> None:
    report = run_stage42_offline(tmp_path)
    conn = sqlite3.connect(str(tmp_path / "stage42.db"))
    rows = conn.execute("SELECT outcomes_json, classification, candidate_id FROM decision_records").fetchall()
    assert rows
    for outcomes_json, _cls, _cid in rows:
        outcomes = json.loads(outcomes_json)
        assert list(outcomes) == list(HORIZONS)
        assert set(outcomes.values()) == {"NOT_EVALUATED"}
    count = conn.execute("SELECT COUNT(*) FROM decision_records").fetchone()[0]
    conn.execute(
        "UPDATE decision_records SET classification='TAMPER' WHERE id=1"
    )
    conn.commit()
    conn.close()
    rebuilt = run_stage42_offline(tmp_path)
    conn = sqlite3.connect(str(tmp_path / "stage42.db"))
    tampered = conn.execute("SELECT classification FROM decision_records WHERE id=1").fetchone()[0]
    conn.close()
    assert tampered != "TAMPER"
    assert rebuilt["forward_evaluation"]["outcomes_calculated"] is False
    assert rebuilt["forward_evaluation"]["look_ahead_bias"] is False
    assert report["exceptional_genuine_count"] == 0


def test_mock_versus_genuine_separation(tmp_path: Path) -> None:
    report = run_stage42_offline(tmp_path)
    kinds = {row["evidence_kind"] for row in report["api_candidates"]}
    assert "GENUINE_PROVIDER" in kinds
    assert "MOCK" in kinds
    for row in report["api_candidates"]:
        if row["evidence_kind"] == "MOCK":
            assert row["mocked"] is True
            assert row["not_a_live_opportunity"] is True
    genuine = [row for row in report["api_candidates"] if row["evidence_kind"] == "GENUINE_PROVIDER"]
    assert len(genuine) == 10
    absent = [row for row in genuine if "absent_from_batch" in str(row) or row["mint"] not in OBSERVED_MINTS]
    assert len(absent) == 6
    for row in genuine:
        if row["mint"] not in OBSERVED_MINTS:
            assert row["classification"] in {"STALE_DATA", "INSUFFICIENT_DATA"}
            assert row["classification"] not in {"SECURITY_BLOCKED"}


def test_production_thresholds_and_database_untouched(tmp_path: Path) -> None:
    catalog = project_live_catalog_path()
    before = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else (None, None)
    run_stage42_offline(tmp_path)
    after = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else (None, None)
    assert before == after
    assert tmp_path.name != "meme_hunter.db"
    assert UNSCORED == "UNSCORED"


def test_read_only_api_no_collection(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_stage42_offline(tmp_path)
    import app.api.research as research_api
    from app.services.stage42_opportunity_hunter import research_api_payload

    payload = research_api_payload(tmp_path)
    monkeypatch.setattr(research_api, "_payload", lambda: payload)
    coverage = client.get("/api/v1/research/coverage")
    candidates = client.get("/api/v1/research/candidates")
    status = client.get("/api/v1/research/status")
    assert coverage.status_code == 200
    body = coverage.json()
    assert body["tokens_requested"] == 10
    assert body["tokens_observed"] == 4
    assert body["tokens_absent"] == 6
    assert body["known_liquidity"] == 0
    assert body["provider_timestamps"] == 0
    assert body["collection_triggered"] is False
    assert body["mocked_displayed_as_live"] is False
    assert candidates.status_code == 200
    assert candidates.json()["collection_triggered"] is False
    assert status.json()["live_http"] is False
    assert status.json()["engine_kind"] == ENGINE_KIND
    assert client.post("/api/v1/research/coverage").status_code in {405, 404, 422}


def test_no_unauthorized_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fail(*_a, **_k):
        raise AssertionError("network not allowed in Stage 42")

    monkeypatch.setattr("httpx.Client.request", fail)
    monkeypatch.setattr("httpx.AsyncClient.request", fail)
    report = run_stage42_offline(tmp_path)
    assert report["live_http_executed"] is False


def test_narrative_catalog_extended() -> None:
    cats = {str(item["category"]) for item in TOPIC_CATALOG}
    assert "celebrity" in cats
    assert "politics" in cats
    assert "technology" in cats
    assert "gaming" in cats
    assert "sports" in cats
    assert "internet_culture" in cats
    assert "cryptocurrency" in cats
    assert "emerging_meme_community" in cats


def test_stage43_manifest_not_executed() -> None:
    manifest = proposed_stage43_manifest()
    assert manifest["executed"] is False
    assert manifest["max_http_get_attempts"] == 5
    assert len(manifest["requests"]) == 5
    assert manifest["required_operator_authorization"] == STAGE43_CONFIRM
    assert all(row["url"].startswith("https://") for row in manifest["requests"])
    assert "token-profiles/latest/v1" in manifest["requests"][0]["url"]


def test_write_isolated_stage42_artifacts() -> None:
    report = run_stage42_offline()
    root = isolated_stage42_dir()
    for name in (
        "report.json",
        "stage42.db",
        "opportunity_contract.json",
        "narrative_contract.json",
        "discovery_plan.json",
        "proposed_stage43_manifest.json",
    ):
        assert (root / name).is_file()
    assert report["stage"] == 42
    assert report["rule_version"] == RULE_VERSION
    assert report["stage43_not_executed"] is True
    assert report["engine_kind"] == ENGINE_KIND
    assert report["dashboard_coverage"]["tokens_requested"] == 10
    assert report["dashboard_coverage"]["tokens_observed"] == 4
    assert report["dashboard_coverage"]["tokens_absent"] == 6
    assert report["dashboard_coverage"]["known_liquidity"] == 0
    assert report["dashboard_coverage"]["provider_timestamps"] == 0
