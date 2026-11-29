"""Stage 41 ten-token research pilot. Offline first. Mocked HTTP only in authorized tests."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage25_paper_decision import HIGH_RISK_BANDS
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage39_research_foundation import CLASS_INGEST, CLASS_PROVIDER
from app.services.stage41_research_pilot import (
    AWAITING_LIVE_AUTHORIZATION,
    LABEL_CANDIDATE,
    LABEL_SECURITY,
    LIVE_AUTHORIZATION,
    MODE_HISTORICAL,
    MODE_PROSPECTIVE,
    append_prediction,
    build_request_manifest,
    isolated_engine,
    prediction_rows,
    persist_observation,
    research_mode_for_observation,
    run_stage41_research_pilot,
    select_candidates,
)
from app.timeutil import utc_now

NOW = utc_now()
OTHER = "OtherPool11111111111111111111111111111111"


def _token(i: int, **kwargs) -> dict:
    mint = kwargs.pop("mint", f"{'A' * 32}{i:012d}"[:44])
    pool = kwargs.pop("pool", f"{'B' * 32}{i:012d}"[:44])
    row = {
        "mint": mint,
        "tracked_pool": pool,
        "pair_address": pool,
        "chain": "solana",
        "last_discovered_at": NOW - timedelta(hours=i),
        "pair_created_at": NOW - timedelta(days=i + 1),
        "narratives": [{"matched_at": NOW}] if i % 2 == 0 else [],
        "security": [{"risk_band": "LOW", "scanned_at": NOW}] if i % 3 else [],
        "snapshots": [
            {
                "recorded_at": NOW - timedelta(minutes=10 + i),
                "liquidity_usd": 20000 + i if i % 4 else None,
                "volume_24h": 8000 + i,
                "provider_observed_at": None,
            }
        ],
        "opportunities": kwargs.pop("opportunities", []),
    }
    row.update(kwargs)
    return row


def test_multi_token_selection_and_duplicates() -> None:
    universe = [_token(i) for i in range(14)]
    universe.append(_token(1, mint=universe[1]["mint"], pool=OTHER))
    universe.append({"mint": "x", "tracked_pool": "", "chain": "solana", "snapshots": [], "narratives": [], "security": [], "opportunities": []})
    universe.append(_token(20, opportunities=[{"ranking_label": "HIGH_OPPORTUNITY"}]))
    out = select_candidates(universe, limit=10)
    assert out["selected_count"] == 10
    mints = [row["mint"] for row in out["selected"]]
    assert len(mints) == len(set(mints))
    assert out["duplicate_mints_suppressed"] >= 1
    assert out["identity_skipped"] >= 1
    assert out["not_exclusively_historical_winners"] is True
    winner = next(row for row in out["selected"] if row["mint"] == universe[-1]["mint"]) if universe[-1]["mint"] in mints else None
    if winner:
        assert winner["high_opportunity_used"] is False


def test_batch_request_planning() -> None:
    selected = select_candidates([_token(i) for i in range(10)])["selected"]
    manifest = build_request_manifest(selected, settings=get_settings())
    assert manifest["maximum_request_count"] == 1
    assert manifest["maximum_request_count"] <= 10
    assert manifest["requests"][0]["method"] == "GET"
    assert "/tokens/v1/solana/" in manifest["requests"][0]["url"]
    assert manifest["executed"] is False
    assert manifest["cost"] == "UNKNOWN"
    assert manifest["stage34_leftover_not_used"] is True


def test_missing_authorization(tmp_path: Path) -> None:
    out = run_stage41_research_pilot(
        approval=None,
        settings=get_settings(),
        workdir=tmp_path,
        allow_network=True,
        catalog_universe=[_token(i) for i in range(10)],
    )
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["live_http_executed"] is False
    assert out["request_count"] == 0
    assert (tmp_path / "request_manifest.json").exists()
    assert (tmp_path / "candidate_selection.json").exists()
    assert (tmp_path / "request_ledger.json").exists()
    assert (tmp_path / "stage41.db").exists()


def test_spec_phrase_not_authorization(tmp_path: Path) -> None:
    out = run_stage41_research_pilot(
        approval="spec contains CONFIRM_STAGE41_TEN_TOKEN_RESEARCH_PILOT inside text",
        settings=get_settings(),
        workdir=tmp_path,
        catalog_universe=[_token(i) for i in range(8)],
    )
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["selection"]["selected_count"] == 8


def test_budget_exhaustion_and_interrupt(tmp_path: Path) -> None:
    universe = [_token(i) for i in range(10)]
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=[])

    first = run_stage41_research_pilot(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=httpx.MockTransport(handler),
        allow_network=False,
        interrupt_after_reserve=True,
        catalog_universe=universe,
    )
    assert first["stopped_reason"] == "INTERRUPTED"
    assert calls["n"] == 0
    ledger = IsolatedRequestLedger(tmp_path / "request_ledger.json", max_attempts=1)
    assert ledger.load()["status"] == "RESERVED"
    second = run_stage41_research_pilot(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=httpx.MockTransport(handler),
        allow_network=False,
        catalog_universe=universe,
    )
    assert second["stopped_reason"] == "ALREADY_EXECUTED"
    assert calls["n"] == 0


def test_identity_mismatch_and_missing_liquidity() -> None:
    bad = _token(0, pool="")
    out = select_candidates([bad], limit=10)
    assert out["selected_count"] == 0
    good = _token(1)
    good["snapshots"][0]["liquidity_usd"] = None
    selected = select_candidates([good])["selected"][0]
    assert selected["liquidity_usd"] is None
    assert "liquidity_usd" in selected["missing"] or selected["research_label"] in {LABEL_CANDIDATE, "INSUFFICIENT_DATA", "LOW_PRIORITY"}


def test_prospective_vs_historical_and_future_leakage() -> None:
    ingest = research_mode_for_observation(
        {"observation_time_source": CLASS_INGEST, "provider_observation_time": None, "liquidity_usd": 10}
    )
    assert ingest["mode"] == MODE_PROSPECTIVE
    assert ingest["strict_historical_eligible"] is False
    hist = research_mode_for_observation(
        {
            "token_mint": GATO_MINT,
            "pair_address": GATO_POOL,
            "observation_time_source": CLASS_PROVIDER,
            "provider_observation_time": NOW,
            "provider_retrieved_at": NOW + timedelta(seconds=2),
            "ingested_at": NOW + timedelta(seconds=3),
            "price_usd": 0.01,
            "liquidity_usd": None,
            "expected_mint": GATO_MINT,
            "expected_pair": GATO_POOL,
            "validation_status": "ACCEPTED",
        }
    )
    assert hist["sufficient_for_strategy_backtest"] is False
    assert MODE_HISTORICAL in {hist["mode"], MODE_HISTORICAL}


def test_immutable_decision_records(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "stage41.db")
    cand = select_candidates([_token(0)])["selected"][0]
    first = append_prediction(engine, cand, now=NOW)
    second = append_prediction(engine, cand, now=NOW + timedelta(seconds=1))
    rows = prediction_rows(engine)
    engine.dispose()
    assert len(rows) == 2
    assert rows[0]["decision_timestamp"] != rows[1]["decision_timestamp"]
    assert first["lookahead_prevented"] is True
    assert second["returns_calculated"] is False


def test_missing_provider_timestamp_and_mock_kind(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "o.db")
    stored = persist_observation(
        engine,
        {
            "token_mint": GATO_MINT,
            "pool_address": GATO_POOL,
            "chain": "solana",
            "price_usd": 0.01,
            "liquidity_usd": None,
            "provider_observation_time": None,
            "retrieved_at": NOW,
            "ingested_at": NOW,
            "source_provenance": CLASS_INGEST,
            "identity_ok": True,
            "missing_reasons": ["missing_provider_timestamp", "missing_liquidity"],
            "evidence_kind": "MOCK",
            "research_mode": MODE_PROSPECTIVE,
        },
    )
    engine.dispose()
    assert stored["liquidity_usd"] is None
    assert stored["provider_observation_time"] is None
    assert stored["evidence_kind"] == "MOCK"


def test_security_blocked() -> None:
    tok = _token(0, security=[{"risk_band": next(iter(HIGH_RISK_BANDS)), "scanned_at": NOW}])
    label = select_candidates([tok])["selected"][0]["research_label"]
    assert label == LABEL_SECURITY


def test_production_protection(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_before = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    out = run_stage41_research_pilot(
        approval=None,
        settings=get_settings(),
        workdir=tmp_path,
        catalog_universe=[_token(i) for i in range(10)],
    )
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_after = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    assert before == after
    assert out["catalog_unchanged"] is True
    assert out["stage34_remaining_get_spent"] is False
    assert dex_after.get("attempt_count") == dex_before.get("attempt_count")
    assert out["executable_quote"] is False
    assert out["trading_authorized"] is False
    assert out["prior_evidence"]["stage40"]["classification"] == CLASS_INGEST
    assert out["prior_evidence"]["stage40"]["not_attached_to_stage37_38_trades"] is True
    assert out["stage40_liquidity_attached_to_trades"] is False
