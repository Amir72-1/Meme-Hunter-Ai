"""Stage 31 trustworthy observation pipeline. Isolated DB. No trades."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.market_data import (
    CLOCK_INGEST_ONLY,
    CLOCK_PROVIDER,
    DiscoveredAddress,
    NormalizedMarket,
    extract_provider_timestamp,
    normalize_pair,
)
from app.services.stage30_opportunity_audit import evaluate_token
from app.services.stage31_observation_pipeline import (
    Stage31MigrationError,
    adapt_dex_pair_payload,
    adapt_gecko_trade_payload,
    adapt_normalized_market,
    apply_isolated_schema,
    isolated_engine,
    persist_identity_observation,
    persist_observation,
    refuse_recorded_at_backfill,
    run_stage31_observation_pipeline,
    validate_observation,
)

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
MINT = "Stage31Mint1111111111111111111111111111111"
POOL = "Stage31Pool1111111111111111111111111111111"
OTHER = "OtherPool11111111111111111111111111111111"


def _dex(*, ts: bool = True, pair: str = POOL, mint_price: str = "1.0", liq: float | None = 25000, when: datetime = NOW) -> dict:
    payload: dict = {
        "chainId": "solana",
        "pairAddress": pair,
        "priceUsd": mint_price,
        "baseToken": {"address": MINT, "name": "S31", "symbol": "S31"},
        "quoteToken": {"address": "So11111111111111111111111111111111111111112"},
        "volume": {"h24": 1000},
        "pairCreatedAt": int((when - timedelta(days=2)).timestamp() * 1000),
    }
    if liq is not None:
        payload["liquidity"] = {"usd": liq}
    if ts:
        payload["updatedAt"] = int(when.timestamp() * 1000)
    return payload


def test_genuine_provider_timestamp() -> None:
    pair = _dex()
    obs, raw = extract_provider_timestamp(pair)
    assert obs == NOW
    assert raw is not None
    adapted = adapt_dex_pair_payload(pair, token_mint=MINT, retrieved_at=NOW + timedelta(seconds=1), ingested_at=NOW + timedelta(seconds=2), expected_pair=POOL)
    assert adapted["observation_time_source"] == CLOCK_PROVIDER
    assert adapted["provider_observation_time"] == NOW
    assert adapted["provider_retrieved_at"] != adapted["provider_observation_time"]
    assert adapted["eligible_for_provider_clock_backtest"] is True


def test_missing_provider_timestamp() -> None:
    adapted = adapt_dex_pair_payload(_dex(ts=False), token_mint=MINT, ingested_at=NOW, expected_pair=POOL)
    assert adapted["provider_observation_time"] is None
    assert adapted["observation_time_source"] == CLOCK_INGEST_ONLY
    assert adapted["eligible_for_provider_clock_backtest"] is False


def test_provider_clock_vs_ingestion_clock() -> None:
    retrieved = NOW + timedelta(seconds=5)
    ingested = NOW + timedelta(seconds=9)
    adapted = adapt_dex_pair_payload(_dex(), token_mint=MINT, retrieved_at=retrieved, ingested_at=ingested, expected_pair=POOL)
    assert adapted["provider_observation_time"] == NOW
    assert adapted["provider_retrieved_at"] == retrieved
    assert adapted["ingested_at"] == ingested


def test_http_time_is_not_provider_time() -> None:
    pair = _dex(ts=False)
    market = normalize_pair(pair, DiscoveredAddress(token_address=MINT), get_settings(), snapshot_at=NOW)
    assert market.provider_observation_time is None
    assert market.observation_time_source == CLOCK_INGEST_ONLY
    assert market.provider_retrieved_at == NOW
    assert market.pair_created_at != market.provider_observation_time or market.provider_observation_time is None


def test_future_timestamps() -> None:
    future = NOW + timedelta(hours=3)
    record = {
        "token_mint": MINT,
        "pair_address": POOL,
        "provider_observation_time": future,
        "provider_retrieved_at": NOW,
        "ingested_at": NOW,
        "observation_time_source": CLOCK_PROVIDER,
        "liquidity_usd": 1000,
    }
    out = validate_observation(record, now=NOW, expected_mint=MINT, expected_pair=POOL)
    assert "future_timestamp" in out["reject_reasons"]
    assert out["eligible_for_provider_clock_backtest"] is False
    assert out["evidence_quality"] == "INVALID"


def test_out_of_order_observations() -> None:
    first = {
        "token_mint": MINT,
        "pair_address": POOL,
        "provider_observation_time": NOW,
        "ingested_at": NOW,
        "observation_time_source": CLOCK_PROVIDER,
        "liquidity_usd": 1000,
    }
    later_ingest = {
        **first,
        "provider_observation_time": NOW - timedelta(minutes=10),
        "ingested_at": NOW + timedelta(minutes=1),
    }
    out = validate_observation(later_ingest, now=NOW + timedelta(minutes=1), expected_mint=MINT, expected_pair=POOL, previous=first)
    assert out["out_of_order"] is True
    assert "out_of_order_arrival" in out["reject_reasons"]
    assert out["eligible_for_provider_clock_backtest"] is True


def test_duplicate_observations(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "s31.db")
    row = adapt_dex_pair_payload(_dex(), token_mint=MINT, ingested_at=NOW, expected_pair=POOL)
    first = persist_observation(engine, row)
    second = persist_observation(engine, row)
    assert first.get("id")
    assert second["validation_status"] == "DUPLICATE"
    assert second["duplicate_of"] == first["id"]
    engine.dispose()


def test_pair_mismatch() -> None:
    adapted = adapt_dex_pair_payload(_dex(pair=OTHER), token_mint=MINT, ingested_at=NOW, expected_pair=POOL)
    assert "pair_mismatch" in adapted["reject_reasons"]
    assert adapted["eligible_for_provider_clock_backtest"] is False


def test_missing_liquidity() -> None:
    adapted = adapt_dex_pair_payload(_dex(liq=None), token_mint=MINT, ingested_at=NOW, expected_pair=POOL)
    assert adapted["liquidity_usd"] is None
    assert "missing_liquidity" in adapted["reject_reasons"]
    assert adapted["liquidity_usd"] != 0


def test_wrong_token() -> None:
    record = {
        "token_mint": OTHER,
        "pair_address": POOL,
        "provider_observation_time": NOW,
        "ingested_at": NOW,
        "observation_time_source": CLOCK_PROVIDER,
        "liquidity_usd": 1000,
    }
    out = validate_observation(record, now=NOW, expected_mint=MINT, expected_pair=POOL)
    assert "wrong_token" in out["reject_reasons"]


def test_no_historical_backfill() -> None:
    with pytest.raises(Stage31MigrationError, match="must not be copied"):
        refuse_recorded_at_backfill("recorded_at")
    ingest_token = {
        "mint": MINT,
        "last_discovered_at": NOW,
        "tracked_pool": POOL,
        "pair_address": POOL,
        "snapshots": [
            {"price_usd": 1.0, "liquidity_usd": 20000, "pair_address": POOL, "recorded_at": NOW},
            {"price_usd": 1.2, "liquidity_usd": 20000, "pair_address": POOL, "recorded_at": NOW + timedelta(hours=1)},
        ],
    }
    assert evaluate_token(ingest_token)["eligible"] is False


def test_gecko_provider_timestamp_not_http() -> None:
    trade = {"attributes": {"block_timestamp": NOW.isoformat(), "price_to_in_usd": "1.5", "pool_address": POOL, "volume_in_usd": "10"}}
    adapted = adapt_gecko_trade_payload(trade, token_mint=MINT, retrieved_at=NOW + timedelta(seconds=4), ingested_at=NOW + timedelta(seconds=5), expected_pair=POOL, liquidity_usd=9000)
    assert adapted["provider_observation_time"] == NOW
    assert adapted["provider_retrieved_at"] != adapted["provider_observation_time"]
    assert adapted["provider_name"] == "geckoterminal"


def test_identity_not_promoted(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "s31.db")
    row = persist_identity_observation(
        engine,
        {
            "token_mint": MINT,
            "pool_address": POOL,
            "dex": "pumpswap",
            "evidence_source": "mock",
            "observation_timestamp": NOW,
            "verification_status": "VERIFIED",
        },
    )
    assert row["is_current_verification"] == 0
    assert row["promoted_to_current_verification"] is False
    with engine.connect() as conn:
        current = conn.execute(text("SELECT COUNT(*) FROM stage31_pair_identity_observations WHERE is_current_verification = 1")).scalar()
    assert int(current or 0) == 0
    engine.dispose()


def test_live_catalog_migration_refused() -> None:
    live = f"sqlite:///{project_live_catalog_path().as_posix()}"
    with pytest.raises(Stage31MigrationError, match="Live production catalog"):
        apply_isolated_schema(live)


def test_no_production_database_changes_or_http(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    out = run_stage31_observation_pipeline(settings=get_settings(), workdir=tmp_path, persist_fixtures=True)
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    assert before == after
    assert out["catalog_unchanged"] is True
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["scheduler_started"] is False
    assert out["live_solana_rpc"] is False
    assert out["external_request"] is False
    assert out["isolated_migration"]["provider_timestamps_backfilled"] is False
    assert (tmp_path / "report.json").is_file()


def test_normalize_pair_preserves_provider_time() -> None:
    market = normalize_pair(_dex(), DiscoveredAddress(token_address=MINT), get_settings(), snapshot_at=NOW + timedelta(seconds=8))
    assert isinstance(market, NormalizedMarket)
    assert market.provider_observation_time == NOW
    assert market.observation_time_source == CLOCK_PROVIDER
    adapted = adapt_normalized_market(market, expected_pair=POOL)
    assert adapted["provider_observation_time"] == NOW
    assert adapted["observation_time_source"] == CLOCK_PROVIDER
