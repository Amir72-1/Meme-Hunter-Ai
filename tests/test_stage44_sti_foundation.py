"""Stage 44 Smart Trader Intelligence. Offline. Mock fixtures only."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.data_protection import project_live_catalog_path
from app.services.stage42_opportunity_hunter import REQUESTED_MINTS
from app.services.stage43_fresh_discovery import isolated_stage43_dir, stage34_unspent
from app.services.stage44_sti_foundation import (
    ENGINE_KIND,
    hunter_sti_gate,
    isolated_stage44_dir,
    reconstruct_positions,
    run_stage44_offline,
    validate_wallet,
    verify_stage43_evidence,
)

NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)


def test_stage43_evidence_frozen() -> None:
    evidence = verify_stage43_evidence()
    assert evidence["matches_required"] is True
    assert evidence["genuine_candidates"] == 30
    assert evidence["already_extended"] == 11
    assert evidence["insufficient_data"] == 17
    assert evidence["stale_data"] == 2
    assert evidence["exceptional_genuine"] == 0
    assert evidence["http_gets"] == 4
    assert evidence["stage43_remaining"] == 1
    assert evidence["live_http_repeated"] is False
    assert stage34_unspent()["remaining_unspent"] is True
    ledger = json.loads((isolated_stage43_dir() / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["attempt_count"] == 4
    assert ledger["max_attempts"] == 5


def test_transfers_airdrops_duplicates_failed_and_missing_basis() -> None:
    events = [
        {"signature": "a", "direction": "AIRDROP", "mint": "m", "token_qty": 10, "quote_usd": "UNKNOWN", "fee_usd": "UNKNOWN", "block_timestamp": "2026-01-01T00:00:00+00:00"},
        {"signature": "b", "direction": "SELL", "mint": "m", "token_qty": 10, "quote_usd": 50, "fee_usd": 0.1, "block_timestamp": "2026-01-02T00:00:00+00:00"},
        {"signature": "b", "direction": "SELL", "mint": "m", "token_qty": 10, "quote_usd": 50, "fee_usd": 0.1, "block_timestamp": "2026-01-02T00:00:00+00:00"},
        {"signature": "c", "direction": "FAILED_TRANSACTION", "mint": "m", "token_qty": 1, "quote_usd": 1, "fee_usd": 0, "block_timestamp": "2026-01-03T00:00:00+00:00"},
        {"signature": "d", "direction": "TRANSFER_IN", "mint": "n", "token_qty": 2, "quote_usd": "UNKNOWN", "fee_usd": "UNKNOWN", "block_timestamp": "2026-01-04T00:00:00+00:00"},
        {"signature": "e", "direction": "TRANSFER_OUT", "mint": "n", "token_qty": 1, "quote_usd": "UNKNOWN", "fee_usd": "UNKNOWN", "block_timestamp": "2026-01-05T00:00:00+00:00"},
    ]
    recon = reconstruct_positions(events)
    assert recon["closed"][0]["realized_gross_usd"] == "UNKNOWN"
    assert recon["closed"][0]["cost_basis_unknown"] is True
    assert "duplicate" in recon["skipped"]
    assert "failed" in recon["skipped"]
    assert recon["open"][0]["qty"] == 1
    assert recon["open"][0]["cost_basis_usd"] == "UNKNOWN"


def test_partial_multi_entry_and_missing_fees() -> None:
    events = [
        {"signature": "1", "direction": "BUY", "mint": "m", "token_qty": 10, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": "t1"},
        {"signature": "2", "direction": "BUY", "mint": "m", "token_qty": 10, "quote_usd": 20, "fee_usd": 0.1, "block_timestamp": "t2"},
        {"signature": "3", "direction": "SELL", "mint": "m", "token_qty": 5, "quote_usd": 8, "fee_usd": 0.1, "block_timestamp": "t3", "partial": True},
        {"signature": "4", "direction": "BUY", "mint": "z", "token_qty": 1, "quote_usd": 5, "fee_usd": "UNKNOWN", "block_timestamp": "t4"},
        {"signature": "5", "direction": "SELL", "mint": "z", "token_qty": 1, "quote_usd": 6, "fee_usd": "UNKNOWN", "block_timestamp": "t5"},
    ]
    recon = reconstruct_positions(events)
    first = recon["closed"][0]
    assert first["realized_gross_usd"] == pytest.approx(3.0)
    assert first["realized_after_cost_usd"] != "UNKNOWN"
    missing_fee = recon["closed"][1]
    assert missing_fee["realized_gross_usd"] == pytest.approx(1.0)
    assert missing_fee["realized_after_cost_usd"] == "UNKNOWN"
    assert missing_fee["fees_unknown"] is True
    assert recon["open"][0]["qty"] == pytest.approx(15.0)


def test_undefined_metrics_and_small_sample(tmp_path: Path) -> None:
    report = run_stage44_offline(tmp_path)
    by_wallet = report["api_by_wallet"]
    short = by_wallet[REQUESTED_MINTS[3]]
    assert short["cohort"] == "INSUFFICIENT_HISTORY"
    assert short["performance"]["sample_size"] == 1
    opened = by_wallet[REQUESTED_MINTS[6]]
    assert opened["open"]
    assert opened["performance"]["unrealized_pnl"] == "UNKNOWN"
    fees = by_wallet[REQUESTED_MINTS[7]]
    assert fees["performance"]["realized_pnl_after_cost"] == "UNKNOWN"
    assert fees["score"]["profitability_probability"] == "UNKNOWN"
    assert fees["score"]["not_production_opportunity_score"] is True


def test_cohorts_survivorship_and_suspicious(tmp_path: Path) -> None:
    report = run_stage44_offline(tmp_path)
    cohorts = report["cohorts"]
    assert cohorts.get("CONSISTENT_PROFITABLE") == 1
    assert cohorts.get("HIGH_VARIANCE") == 1
    assert cohorts.get("CONSISTENT_UNPROFITABLE") == 1
    assert cohorts.get("INSUFFICIENT_HISTORY") >= 1
    assert cohorts.get("INCOMPLETE_COST_BASIS") == 1
    assert cohorts.get("SUSPICIOUS_ACTIVITY") == 1
    flagged = report["api_by_wallet"][REQUESTED_MINTS[5]]
    assert "possible_wash_trading" in flagged["flags"]
    assert "developer_linked_wallet" in flagged["flags"]
    assert flagged["score"]["engine_kind"] == ENGINE_KIND


def test_no_lookahead_and_no_present_day_backfill(tmp_path: Path) -> None:
    report = run_stage44_offline(tmp_path)
    for row in report["api_by_wallet"].values():
        assert row["patterns"]["present_day_entry_mcap_or_liq_used"] is False
        assert row["patterns"]["inferred"]["skill"] == "UNKNOWN"
    decision = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert decision["ml"]["rule_based_is_not_trained_ai"] is True
    assert decision["ml"]["status"] == "PREPARED_NOT_TRAINED"


def test_hunter_sti_cannot_override_blockers() -> None:
    sti = {"cohort": "CONSISTENT_PROFITABLE"}
    gated = hunter_sti_gate({"liquidity_usd": "UNKNOWN", "missing": ["liquidity_usd"]}, sti)
    assert gated["overrides_blockers"] is False
    assert gated["usable"] is False
    assert "missing_liquidity" in gated["blockers"]
    blocked = hunter_sti_gate({"classification": "SECURITY_BLOCKED", "pair_identity_ok": False}, sti)
    assert "security_blockers" in blocked["blockers"]
    assert "unverified_identity" in blocked["blockers"]
    stale = hunter_sti_gate({"classification": "STALE_DATA"}, sti)
    assert "stale_data" in stale["blockers"]
    assert gated["automatic_buy_sell"] is False


def test_mock_vs_genuine_and_identity() -> None:
    assert validate_wallet(REQUESTED_MINTS[0])["private_key_present"] is False
    assert validate_wallet("not-a-key")["valid_pubkey"] is False


def test_production_db_and_no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = project_live_catalog_path()
    before = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else (None, None)

    def fail(*_a, **_k):
        raise AssertionError("network not allowed in Stage 44")

    monkeypatch.setattr("httpx.Client.get", fail)
    monkeypatch.setattr("httpx.get", fail)
    report = run_stage44_offline(tmp_path)
    after = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else (None, None)
    assert before == after
    assert report["catalog_unchanged"] is True
    assert report["live_http_executed"] is False
    assert report["rpc_executed"] is False
    assert report["stage45_not_executed"] is True
    assert report["stage43_remaining_unspent"] is True
    assert report["stage34_unspent"] is True
    conn = sqlite3.connect(str(tmp_path / "stage44.db"))
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    for name in (
        "trader_wallets",
        "wallet_observations",
        "historical_transactions",
        "normalized_swaps",
        "token_positions",
        "realized_outcomes",
        "trading_costs",
        "behavioral_features",
        "trader_assessments",
        "pattern_observations",
        "research_decisions",
    ):
        assert name in tables


def test_read_only_api_never_collects(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_stage44_offline(tmp_path)
    from app.api import research as research_api
    from app.services.stage44_sti_foundation import research_traders_payload

    payload = research_traders_payload(tmp_path)
    monkeypatch.setattr(research_api, "_traders", lambda: payload)
    status = client.get("/api/v1/research/traders/status")
    assert status.status_code == 200
    body = status.json()
    assert body["collection_triggered"] is False
    assert body["copy_trading"] is False
    traders = client.get("/api/v1/research/traders")
    assert traders.status_code == 200
    assert traders.json()["mocked_displayed_as_live"] is False
    assert all(row.get("evidence_kind") == "MOCK" for row in traders.json()["items"])
    patterns = client.get("/api/v1/research/traders/patterns")
    assert patterns.status_code == 200
    wallet = REQUESTED_MINTS[0]
    detail = client.get(f"/api/v1/research/traders/{wallet}")
    assert detail.status_code == 200
    assert detail.json()["found"] is True
    assert client.post("/api/v1/research/traders").status_code in {405, 404, 422}


def test_write_stage44_offline_artifacts() -> None:
    report = run_stage44_offline()
    root = isolated_stage44_dir()
    for name in (
        "report.json",
        "stage44.db",
        "trader_contract.json",
        "performance_contract.json",
        "behavioral_features.json",
        "provider_capability_matrix.json",
        "proposed_wallet_pilot.json",
    ):
        assert (root / name).is_file()
    assert report["genuine_wallets"] == 0
    assert report["offline"] is True
    ledger = json.loads((isolated_stage43_dir() / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["attempt_count"] == 4
    proposed = json.loads((root / "proposed_wallet_pilot.json").read_text(encoding="utf-8"))
    assert proposed["executed"] is False
    assert proposed["stage"] == 45
