"""Stage 35 observation quality and research eligibility. Offline. No HTTP."""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage30_opportunity_audit import evaluate_token
from app.services.stage31_observation_pipeline import (
    adapt_dex_pair_payload,
    isolated_engine,
    persist_identity_observation,
    persist_observation,
)
from app.services.stage35_observation_quality import (
    CLASS_INGEST,
    CLASS_INVALID,
    CLASS_PROVIDER,
    CLASS_UNSUPPORTED,
    PERMITTED_USES,
    PROHIBITED_CLAIMS,
    classify_observation,
    run_stage35_observation_quality,
    snapshots_for_stage30,
)

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
OTHER = "OtherPool11111111111111111111111111111111"


def _dex(*, ts: bool = False, pair: str = GATO_POOL, liq: float | None = 20000, price: str = "0.002") -> dict:
    body: dict = {
        "chainId": "solana",
        "pairAddress": pair,
        "priceUsd": price,
        "marketCap": 1000,
        "volume": {"h24": 50},
        "baseToken": {"address": GATO_MINT},
        "quoteToken": {"address": "So11111111111111111111111111111111111111112"},
    }
    if liq is not None:
        body["liquidity"] = {"usd": liq}
    if ts:
        body["updatedAt"] = int(NOW.timestamp() * 1000)
    return body


def _seed(tmp_path: Path, *, ts: bool = False, liq: float | None = 20000) -> Path:
    db = tmp_path / "stage33.db"
    engine = isolated_engine(db)
    row = adapt_dex_pair_payload(
        _dex(ts=ts, liq=liq),
        token_mint=GATO_MINT,
        retrieved_at=NOW,
        ingested_at=NOW + timedelta(seconds=1),
        expected_pair=GATO_POOL,
    )
    persist_observation(engine, {**row, "expected_mint": GATO_MINT, "expected_pair": GATO_POOL})
    persist_identity_observation(
        engine,
        {
            "token_mint": GATO_MINT,
            "pool_address": GATO_POOL,
            "dex": "dexscreener",
            "evidence_source": "stage35_test",
            "observation_timestamp": row.get("provider_observation_time"),
            "verification_status": "HISTORICAL_OBSERVATION",
            "notes": "test",
        },
    )
    engine.dispose()
    return db


def _ledger(tmp_path: Path, *, attempts: int = 1) -> Path:
    path = tmp_path / "request_ledger.json"
    ledger = IsolatedRequestLedger(path, max_attempts=2)
    ledger.reserve_attempt(url="https://api.dexscreener.com/token-pairs/v1/solana/" + GATO_MINT)
    ledger.record_response(
        {
            "http_status": 200,
            "ok": True,
            "error": None,
            "payload": [_dex()],
            "retrieved_at": NOW,
        }
    )
    if attempts != 1:
        raise AssertionError("test helper only seeds one recorded attempt")
    return path


def test_valid_ingest_clock_only_observation() -> None:
    record = adapt_dex_pair_payload(_dex(ts=False), token_mint=GATO_MINT, ingested_at=NOW, expected_pair=GATO_POOL)
    assert classify_observation({**record, "expected_pair": GATO_POOL}) == CLASS_INGEST
    assert record["provider_observation_time"] is None
    assert record["provider_retrieved_at"] != record["provider_observation_time"]
    assert record["ingested_at"] != record["provider_observation_time"]


def test_missing_provider_timestamp() -> None:
    record = {
        "token_mint": GATO_MINT,
        "pair_address": GATO_POOL,
        "provider_observation_time": None,
        "provider_retrieved_at": NOW,
        "ingested_at": NOW,
        "observation_time_source": CLOCK_INGEST_ONLY,
        "liquidity_usd": 10000,
        "expected_pair": GATO_POOL,
    }
    assert classify_observation(record) == CLASS_INGEST


def test_invalid_timestamp() -> None:
    record = {
        "token_mint": GATO_MINT,
        "pair_address": GATO_POOL,
        "provider_observation_time": NOW + timedelta(hours=5),
        "provider_retrieved_at": NOW,
        "ingested_at": NOW,
        "observation_time_source": CLOCK_PROVIDER,
        "liquidity_usd": 10000,
        "expected_pair": GATO_POOL,
    }
    assert classify_observation(record) == CLASS_INVALID
    claimed_missing = {**record, "provider_observation_time": None}
    assert classify_observation(claimed_missing) == CLASS_INVALID


def test_pair_mismatch() -> None:
    record = adapt_dex_pair_payload(_dex(pair=OTHER), token_mint=GATO_MINT, ingested_at=NOW, expected_pair=GATO_POOL)
    assert classify_observation({**record, "expected_pair": GATO_POOL}) == CLASS_INVALID


def test_duplicate_observation(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "dup.db")
    row = adapt_dex_pair_payload(_dex(ts=True), token_mint=GATO_MINT, ingested_at=NOW, expected_pair=GATO_POOL)
    persist_observation(engine, {**row, "expected_mint": GATO_MINT, "expected_pair": GATO_POOL})
    second = persist_observation(engine, {**row, "expected_mint": GATO_MINT, "expected_pair": GATO_POOL})
    assert second["validation_status"] == "DUPLICATE"
    assert classify_observation({**second, "expected_pair": GATO_POOL}) == CLASS_UNSUPPORTED
    engine.dispose()


def test_missing_liquidity() -> None:
    record = adapt_dex_pair_payload(_dex(liq=None), token_mint=GATO_MINT, ingested_at=NOW, expected_pair=GATO_POOL)
    assert record["liquidity_usd"] is None
    assert "missing_liquidity" in record["reject_reasons"]
    assert classify_observation({**record, "expected_pair": GATO_POOL}) == CLASS_INGEST
    assert record["liquidity_usd"] != 0


def test_no_strict_backtest_eligibility() -> None:
    ingest = adapt_dex_pair_payload(_dex(ts=False), token_mint=GATO_MINT, ingested_at=NOW, expected_pair=GATO_POOL)
    token = {
        "mint": GATO_MINT,
        "tracked_pool": GATO_POOL,
        "pair_address": GATO_POOL,
        "last_discovered_at": NOW,
        "snapshots": snapshots_for_stage30([ingest, {**ingest, "ingested_at": NOW + timedelta(hours=1), "price_usd": 0.003}]),
    }
    out = evaluate_token(token)
    assert out["eligible"] is False
    assert "no_provider_price_observations" in out["reasons"]


def test_no_invented_market_returns(tmp_path: Path) -> None:
    db = _seed(tmp_path)
    ledger = _ledger(tmp_path)
    out = run_stage35_observation_quality(
        settings=get_settings(),
        workdir=tmp_path / "out",
        isolated_db=db,
        ledger_path=ledger,
        stage34_report_path=tmp_path / "missing_report.json",
    )
    assert out["research_eligibility"]["invented_market_returns"] is False
    assert out["research_eligibility"]["stage30_evaluate_token"]["eligible"] is False
    for horizon in out["research_eligibility"]["stage30_evaluate_token"]["horizons"].values():
        assert horizon.get("return") is None
        assert horizon.get("status") != "EVALUATED"
    assert set(PROHIBITED_CLAIMS) <= set(out["prohibited_claims"])
    assert "strict_provider_clock_backtesting" in out["prohibited_claims"]
    assert "descriptive_price_and_liquidity_snapshots" in PERMITTED_USES


def test_no_production_writes(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    run_stage35_observation_quality(
        settings=get_settings(),
        workdir=tmp_path / "out",
        isolated_db=_seed(tmp_path),
        ledger_path=_ledger(tmp_path),
        stage34_report_path=tmp_path / "none.json",
    )
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    assert before == after


def test_no_external_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = inspect.getsource(run_stage35_observation_quality)
    assert "httpx" not in source
    assert "DexScreenerClient" not in source
    assert "client.get" not in source

    def boom(*_args, **_kwargs):
        raise AssertionError("Stage 35 must not reserve a provider request")

    db = _seed(tmp_path)
    ledger = _ledger(tmp_path)
    monkeypatch.setattr(IsolatedRequestLedger, "reserve_attempt", boom)
    out = run_stage35_observation_quality(
        settings=get_settings(),
        workdir=tmp_path / "out",
        isolated_db=db,
        ledger_path=ledger,
        stage34_report_path=tmp_path / "none.json",
    )
    assert out["live_http_executed"] is False
    assert out["remaining_stage34_get_spent"] is False
    assert out["http_budget_unchanged"] is True


def test_no_scheduler_or_trading(tmp_path: Path) -> None:
    out = run_stage35_observation_quality(
        settings=get_settings(),
        workdir=tmp_path / "out",
        isolated_db=_seed(tmp_path),
        ledger_path=_ledger(tmp_path),
        stage34_report_path=tmp_path / "none.json",
    )
    assert out["scheduler_started"] is False
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["orders_created"] is False
    assert out["research_eligibility"]["executable_quote_promoted"] is False
    assert out["observation_counts"][CLASS_PROVIDER] == 0
    assert out["observation_counts"][CLASS_INGEST] == 1


def test_provider_timestamped_does_not_invent_ingest_label() -> None:
    record = adapt_dex_pair_payload(_dex(ts=True), token_mint=GATO_MINT, ingested_at=NOW + timedelta(seconds=2), retrieved_at=NOW + timedelta(seconds=1), expected_pair=GATO_POOL)
    assert classify_observation({**record, "expected_pair": GATO_POOL}) == CLASS_PROVIDER
    assert record["provider_observation_time"] != record["provider_retrieved_at"]
    assert record["provider_observation_time"] != record["ingested_at"]
