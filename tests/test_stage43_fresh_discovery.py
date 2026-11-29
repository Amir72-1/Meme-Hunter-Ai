"""Stage 43 fresh discovery pilot. Offline preflight. Mocked HTTP only when tests authorize."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.data_protection import project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.stage41_research_pilot import MAX_CANDIDATES
from app.services.stage42_opportunity_hunter import (
    REQUESTED_MINTS,
    classify_candidate,
    mock_candidates,
    mock_narratives,
)
from app.services.stage43_fresh_discovery import (
    AWAITING,
    LIVE_AUTHORIZATION,
    MAX_BATCH_MINTS,
    MAX_HTTP_GET,
    RULE_VERSION,
    assert_manifest_unchanged,
    dispatch_get,
    extract_discovery_items,
    frozen_request_manifest,
    isolated_stage43_dir,
    provider_capabilities,
    run_stage43_offline,
    select_batch_mints,
    select_liquidity_pool,
    stage34_unspent,
)

NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
FRESH_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def test_missing_authorization_does_not_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a, **_k):
        raise AssertionError("network not allowed without authorization")

    monkeypatch.setattr("httpx.Client.get", fail)
    report = run_stage43_offline(tmp_path, confirmation=None)
    assert report["authorization_status"] == AWAITING
    assert report["live_http_executed"] is False
    assert report["request_count"] == 0
    assert report["spec_phrase_is_not_authorization"] is True
    spec = "CONFIRM_STAGE43_FRESH_DISCOVERY_RESEARCH_PILOT appears in the spec"
    report2 = run_stage43_offline(tmp_path, confirmation=spec)
    assert report2["live_http_executed"] is False
    assert report2["stopped_reason"] == "CONFIRMATION_PHRASE_MISMATCH"


def test_spec_phrase_constant_is_not_auto_dispatch(tmp_path: Path) -> None:
    report = run_stage43_offline(tmp_path, confirmation=LIVE_AUTHORIZATION, transport=None)
    assert report["live_http_executed"] is False
    assert report["authorization_status"] == AWAITING


def test_manifest_scope_and_budget() -> None:
    manifest = frozen_request_manifest()
    assert manifest["max_http_get_attempts"] == MAX_HTTP_GET == 5
    assert manifest["retries"] == 0
    assert manifest["follow_redirects"] is False
    urls = [row.get("url") for row in manifest["requests"] if row.get("url")]
    assert urls[0].endswith("/token-profiles/latest/v1")
    assert urls[1].endswith("/token-boosts/latest/v1")
    assert all("token-boosts/top" not in (row.get("url") or "") for row in manifest["requests"])
    assert manifest["requests"][2]["skip"] is True
    assert "new-pool" in manifest["requests"][2]["skip_reason"].lower() or "new-pool" in manifest["requests"][2]["skip_reason"]
    r4 = manifest["requests"][3]
    assert r4["max_mints"] == MAX_BATCH_MINTS == 30
    assert r4["url_template"].startswith("https://api.dexscreener.com/tokens/v1/solana/")
    r5 = manifest["requests"][4]
    assert r5["max_candidates"] == 1
    assert r5["provider"] == "geckoterminal"
    assert_manifest_unchanged(manifest)
    mutated = json.loads(json.dumps(manifest))
    mutated["requests"][0]["url"] = "https://example.invalid/not-allowed"
    with pytest.raises(RuntimeError, match="MANIFEST_CHANGED"):
        assert_manifest_unchanged(mutated)


def test_request_budget_exhaustion(tmp_path: Path) -> None:
    ledger = IsolatedRequestLedger(tmp_path / "request_ledger.json", max_attempts=MAX_HTTP_GET)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=[]))
    url = frozen_request_manifest()["requests"][0]["url"]
    for _ in range(MAX_HTTP_GET):
        raw = dispatch_get(ledger, url, transport=transport)
        assert raw.get("reserved") is True
    with pytest.raises(LedgerError):
        ledger.allow_provider_request()
    extra = dispatch_get(ledger, url, transport=transport)
    assert extra.get("ok") is False
    assert extra.get("stopped_reason") in {"HTTP_BUDGET", "REQUEST_BUDGET_EXHAUSTED"}


def test_duplicate_wrong_chain_and_stale_exclusion() -> None:
    discovered = [
        {"mint": REQUESTED_MINTS[0], "chain": "solana", "promotional_status": "PROFILE_LISTING"},
        {"mint": GATO_MINT, "chain": "solana", "promotional_status": "PROFILE_LISTING"},
        {"mint": FRESH_MINT, "chain": "ethereum", "promotional_status": "PROFILE_LISTING"},
        {"mint": FRESH_MINT, "chain": "solana", "promotional_status": "PROFILE_LISTING"},
        {"mint": FRESH_MINT, "chain": "solana", "promotional_status": "PAID_BOOST"},
        {"mint": "not-a-key", "chain": "solana", "promotional_status": "PROFILE_LISTING"},
    ]
    batch = select_batch_mints(discovered)
    assert FRESH_MINT in batch["mints"]
    assert GATO_MINT not in batch["mints"]
    assert REQUESTED_MINTS[0] not in batch["mints"]
    assert batch["duplicates_suppressed"] >= 1
    assert batch["wrong_chain_rejected"] >= 1
    assert batch["promotional_status"][FRESH_MINT] == "LISTED_AND_BOOSTED"


def test_paid_boost_versus_organic_and_pool_selection() -> None:
    items = extract_discovery_items(
        [{"chainId": "solana", "tokenAddress": FRESH_MINT, "amount": 50}],
        source="token-boosts/latest",
    )
    assert items[0]["promotional_status"] == "PAID_BOOST"
    pairs = [
        {
            "chainId": "solana",
            "pairAddress": "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m",
            "baseToken": {"address": FRESH_MINT},
            "liquidity": {"usd": 10},
            "pairCreatedAt": 100,
            "_promotional_status": "PAID_BOOST",
        },
        {
            "chainId": "solana",
            "pairAddress": "6QeivnSckumfvp9BEeTyZXeKsatqZYczcC4Ye9CofGH1",
            "baseToken": {"address": FRESH_MINT},
            "pairCreatedAt": 200,
            "_promotional_status": "PROFILE_LISTING",
        },
    ]
    chosen = select_liquidity_pool(pairs)
    assert chosen["skipped"] is False
    assert chosen["candidate"]["missing_dex_liquidity"] is True
    assert "geckoterminal.com" in chosen["url"]


def test_negative_price_is_not_upward_extension() -> None:
    row = {
        **mock_candidates(NOW)[2],
        "price_change_24h": -0.82,
        "pool_age_hours": 30 * 24,
    }
    stage42 = classify_candidate(row, None, NOW)
    stage43 = classify_candidate(row, None, NOW, rule_version=RULE_VERSION)
    assert stage42["classification"] == "ALREADY_EXTENDED"
    assert stage43["classification"] != "ALREADY_EXTENDED"
    assert stage43["explain"]["model_inferences"]["negative_price_move_is_not_upward_pump"] is True


def test_new_pool_already_pumped() -> None:
    row = {
        **mock_candidates(NOW)[0],
        "price_change_24h": 4.0,
        "pool_age_hours": 2,
        "token_age_hours": 3,
        "volume_observation_count": 1,
    }
    out = classify_candidate(row, mock_narratives(NOW)[0], NOW, rule_version=RULE_VERSION)
    assert out["classification"] == "ALREADY_EXTENDED"
    assert out["explain"]["derived_features"]["fresh_pool"] is True


def test_single_observation_acceleration_rejected() -> None:
    row = {
        **mock_candidates(NOW)[0],
        "volume_acceleration": 2.5,
        "volume_observation_count": 1,
        "price_change_24h": 0.1,
    }
    out = classify_candidate(row, mock_narratives(NOW)[0], NOW, rule_version=RULE_VERSION)
    assert out["explain"]["derived_features"]["volume_accelerating"] == "UNKNOWN"
    assert "single-observation acceleration rejected" in out["contradicting"]
    two = classify_candidate({**row, "volume_observation_count": 2}, mock_narratives(NOW)[0], NOW, rule_version=RULE_VERSION)
    assert two["explain"]["derived_features"]["volume_accelerating"] is True


def test_missing_liquidity_security_and_exceptional_gates() -> None:
    rumor = mock_candidates(NOW)[1]
    out = classify_candidate(rumor, mock_narratives(NOW)[1], NOW, rule_version=RULE_VERSION)
    assert "liquidity_usd" in out["missing"]
    assert "security" in out["missing"]
    assert out["classification"] != "SECURITY_BLOCKED"
    assert out["exceptional_qualified"] is False
    boosted = {
        **mock_candidates(NOW)[0],
        "promotional_status": "PAID_BOOST",
        "celebrity_name_only": True,
        "volume_observation_count": 2,
    }
    boosted_out = classify_candidate(boosted, mock_narratives(NOW)[0], NOW, rule_version=RULE_VERSION)
    assert boosted_out["explain"]["model_inferences"]["paid_boost_is_not_organic"] is True
    assert boosted_out["exceptional"]["not_solely_celebrity_name"] is False


def test_immutable_records_and_mock_genuine(tmp_path: Path) -> None:
    report = run_stage43_offline(tmp_path)
    assert report["forward_evaluation"]["outcomes_calculated"] is False
    assert report["genuine_discovered_count"] == 0
    discovered = json.loads((tmp_path / "discovered_candidates.json").read_text(encoding="utf-8"))
    assert discovered["genuine"] == []
    assert discovered["live_collection"] is False


def test_read_only_api_and_production_db(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = project_live_catalog_path()
    before = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else (None, None)
    from app.api import research as research_api
    from app.services.stage43_fresh_discovery import research_api_payload

    payload = research_api_payload(isolated_stage43_dir())
    after = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else (None, None)
    assert before == after
    monkeypatch.setattr(research_api, "_payload", lambda: payload)
    coverage = client.get("/api/v1/research/coverage")
    assert coverage.status_code == 200
    body = coverage.json()
    assert body["collection_triggered"] is False
    assert body["tokens_requested"] == 10
    status = str(body.get("stage43_authorization_status") or "")
    assert "AUTHORIZED_DISPATCHED" in status or "AWAITING" in status
    assert client.post("/api/v1/research/candidates").status_code in {405, 404, 422}


def test_provider_capabilities_have_no_undocumented_new_pool() -> None:
    caps = provider_capabilities()
    assert caps["dexscreener"]["new_pool_listing"]["supported"] is False
    assert caps["geckoterminal"]["new_pool_listing"]["supported"] is False
    assert caps["preferred_new_pool_endpoint"] is None


def test_write_stage43_offline_artifacts() -> None:
    root = isolated_stage43_dir()
    for name in (
        "report.json",
        "request_manifest.json",
        "request_ledger.json",
        "stage43.db",
        "discovered_candidates.json",
        "security_followup_plan.json",
    ):
        assert (root / name).is_file()
    ledger = json.loads((root / "request_ledger.json").read_text(encoding="utf-8"))
    report = json.loads((root / "report.json").read_text(encoding="utf-8"))
    assert ledger["max_attempts"] == 5
    assert ledger["attempt_count"] == 4
    assert report.get("request_count") == 4
    assert report.get("genuine_discovered_count") == 30
    assert stage34_unspent()["remaining_unspent"] is True
    assert MAX_CANDIDATES == 10
    assert report.get("production_scoring_thresholds_modified") is False
