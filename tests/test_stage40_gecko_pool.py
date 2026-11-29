"""Stage 40 bounded Gecko pool GET. Mocked HTTP unless live transport."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage39_research_foundation import (
    CLASS_INGEST,
    CLASS_INVALID,
    CLASS_MISSING,
    align_price_and_liquidity,
    classify_liquidity_evidence,
)
from app.services.stage40_gecko_pool import (
    AWAITING_LIVE_AUTHORIZATION,
    LIVE_AUTHORIZATION,
    PLANNED_PATH,
    catalog_candidates,
    pool_payload_to_liquidity_record,
    proposed_pilots,
    run_stage40_gecko_pool,
)
from app.timeutil import utc_now

OTHER = "OtherPool11111111111111111111111111111111"
WSOL = "So11111111111111111111111111111111111111112"
NOW = utc_now()


def _pool(*, address: str = GATO_POOL, mint: str = GATO_MINT, reserve: str | None = "12500.25") -> dict:
    attrs: dict = {
        "address": address,
        "name": "GATO / SOL",
        "pool_created_at": "2025-06-01T00:00:00Z",
    }
    if reserve is not None:
        attrs["reserve_in_usd"] = reserve
    return {
        "data": {
            "id": f"solana_{address}",
            "type": "pool",
            "attributes": attrs,
            "relationships": {
                "base_token": {"data": {"id": f"solana_{mint}", "type": "token"}},
                "quote_token": {"data": {"id": f"solana_{WSOL}", "type": "token"}},
            },
        }
    }


def _run(tmp_path: Path, handler, **kwargs):
    return run_stage40_gecko_pool(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=httpx.MockTransport(handler),
        allow_network=False,
        catalog_universe=[],
        **kwargs,
    )


def test_missing_authorization(tmp_path: Path) -> None:
    out = run_stage40_gecko_pool(
        approval=None,
        settings=get_settings(),
        workdir=tmp_path,
        allow_network=True,
        catalog_universe=[],
    )
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["live_http_executed"] is False
    assert out["request_count"] == 0
    assert out["spec_phrase_is_not_authorization"] is True
    assert LIVE_AUTHORIZATION == "CONFIRM_STAGE40_BOUNDED_OFFLINE_AUTHORIZED_RESEARCH_COLLECTION"


def test_spec_text_is_not_authorization(tmp_path: Path) -> None:
    out = run_stage40_gecko_pool(
        approval="# spec contains CONFIRM_STAGE40_BOUNDED_OFFLINE_AUTHORIZED_RESEARCH_COLLECTION",
        settings=get_settings(),
        workdir=tmp_path,
        allow_network=True,
        catalog_universe=[],
    )
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["live_http_executed"] is False


def test_valid_liquidity_ingest_clock(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert request.method == "GET"
        assert PLANNED_PATH in str(request.url)
        assert "/trades" not in str(request.url)
        return httpx.Response(200, json=_pool())

    out = _run(tmp_path, handler)
    assert calls["n"] == 1
    obs = out["liquidity_observation"]
    assert obs["classification"] == CLASS_INGEST
    assert obs["liquidity_usd"] == 12500.25
    assert obs["source_observation_time"] is None
    assert obs["retrieved_at"] is not None
    assert obs["ingested_at"] is not None
    assert obs["evidence_kind"] == "MOCK_TRANSPORT"
    assert out["research_eligibility"]["liquidity_aligned_to_stage37_38_trades"] is False
    assert out["executable_quote"] is False
    assert out["multi_token_pilots_executed"] is False


def test_missing_liquidity(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_pool(reserve=None))

    out = _run(tmp_path, handler)
    obs = out["liquidity_observation"]
    assert obs["classification"] == CLASS_MISSING
    assert obs["liquidity_usd"] is None
    assert obs["liquidity_usd"] != 0


def test_explicit_zero_liquidity() -> None:
    rec = pool_payload_to_liquidity_record(
        _pool(reserve="0"),
        retrieved_at=NOW,
        ingested_at=NOW,
        evidence_kind="MOCK",
    )
    assert rec["zero_explicitly_observed"] is True
    assert rec["liquidity_usd"] == 0
    assert rec["classification"] == CLASS_INGEST


def test_wrong_pool(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_pool(address=OTHER))

    out = _run(tmp_path, handler)
    assert out["stopped_reason"] == "WRONG_POOL"
    assert out["accepted"] is False


def test_wrong_mint() -> None:
    rec = pool_payload_to_liquidity_record(
        _pool(mint=WSOL),
        retrieved_at=NOW,
        ingested_at=NOW,
        evidence_kind="MOCK",
    )
    assert rec["classification"] == CLASS_INVALID
    assert rec["mint_orientation_ok"] is False
    assert "wrong_token" in rec["missing_reasons"]


def test_timestamp_mismatch_and_future_leakage() -> None:
    price = {
        "chain": "solana",
        "token_mint": GATO_MINT,
        "pair_address": GATO_POOL,
        "provider_name": "geckoterminal",
        "provider_observation_time": NOW - timedelta(hours=6),
    }
    liq = classify_liquidity_evidence(
        {
            "token_mint": GATO_MINT,
            "chain": "solana",
            "pool_address": GATO_POOL,
            "liquidity_usd": 10,
            "provider": "geckoterminal",
            "source_observation_time": NOW,
            "retrieved_at": NOW,
            "ingested_at": NOW,
            "evidence_kind": "MOCK",
        }
    )
    out = align_price_and_liquidity(price, liq)
    assert out["aligned"] is False
    assert "timestamp_mismatch" in out["reasons"]
    assert "future_data_leakage" in out["reasons"]


def test_budget_and_duplicate_dispatch(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_pool())

    first = _run(tmp_path, handler)
    second = _run(tmp_path, handler)
    assert first["request_count"] == 1
    assert second["stopped_reason"] == "ALREADY_EXECUTED"
    assert second["request_count"] == 0
    assert calls["n"] == 1


def test_interrupted_request(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_pool())

    out = _run(tmp_path, handler, interrupt_after_reserve=True)
    assert out["stopped_reason"] == "INTERRUPTED"
    assert calls["n"] == 0
    ledger = IsolatedRequestLedger(tmp_path / "request_ledger.json", max_attempts=1)
    assert ledger.load()["status"] == "RESERVED"


def test_production_db_and_stage34_unspent(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_before = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_pool())

    out = _run(tmp_path, handler)
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_after = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    assert before == after
    assert out["catalog_unchanged"] is True
    assert dex_after.get("attempt_count") == dex_before.get("attempt_count")
    assert out["stage34_remaining_get_spent"] is False
    assert out["prior_evidence"]["stage37"]["official_confirmation_supplied"] is False
    assert out["prior_evidence"]["stage38"]["official_confirmation_supplied"] is False


def test_multi_token_candidate_prioritization() -> None:
    universe = [
        {"mint": "a", "tracked_pool": "pa", "last_discovered_at": NOW, "narratives": [], "security": [], "snapshots": []},
        {
            "mint": "b",
            "tracked_pool": "pb",
            "last_discovered_at": NOW,
            "narratives": [{"x": 1}],
            "security": [{"y": 1}],
            "snapshots": [{"recorded_at": NOW, "liquidity_usd": None}],
        },
        {"mint": GATO_MINT, "tracked_pool": GATO_POOL, "last_discovered_at": NOW, "narratives": [], "security": [], "snapshots": []},
    ]
    cands = catalog_candidates(universe=universe)
    pilots = proposed_pilots(cands)
    assert pilots["10"]["executed"] is False
    assert pilots["25"]["maximum_request_count"] == 25
    assert pilots["50"]["estimated_cost"] == "UNKNOWN"
    selected = [row["mint"] for row in cands]
    assert GATO_MINT in selected
    planned = proposed_pilots(cands)["10"]["planned_request_count"]
    assert planned >= 1
    assert all(item["mint"] != GATO_MINT for item in plan_requested(cands))


def plan_requested(cands):
    from app.services.stage39_research_foundation import plan_requests

    return plan_requests(cands, budget={"requests_per_day": 10, "per_provider": {"geckoterminal": 10}})["requested"]
